"""finminer GCP 인프라.

2026-12-18 콘솔로 만든 리소스를 `pulumi import`로 가져온 뒤 정리한 코드다 (#40).
이후 변경은 콘솔이 아니라 이 코드로 한다.

- 프로젝트 ID, 알림 채널 ID는 스택 설정(Pulumi.<stack>.yaml, git 제외)에 둔다. 저장소가 공개이기 때문.
- 모든 리소스는 protect=True. 삭제하려면 코드에서 protect를 먼저 풀어야 한다.
- VM 안의 설정(Docker, fstab, cron 백업)은 Pulumi가 관리하지 않는다. 절차는 #41.
"""

import pulumi
import pulumi_gcp as gcp

gcp_config = pulumi.Config("gcp")
config = pulumi.Config()

project = gcp_config.require("project")
region = gcp_config.require("region")
zone = gcp_config.require("zone")
alert_channel_id = config.require("alertChannelId")
# 웹 공개 (#109). 도메인·허용 계정은 개인 정보라 스택 설정(Pulumi.<stack>.yaml, git 제외)에만 둔다
web_domain = config.require("webDomain")
iap_members = config.require_object("iapMembers")  # 예: ["user:me@example.com"]
# IAP용 OAuth 클라이언트 (콘솔에서 만듦, docs/deploy.md). Google 관리형 클라이언트는 조직 내부 사용자만 받아
# 조직이 없는 개인 gmail은 허용 목록에 있어도 "You don't have access"가 난다.
iap_client_id = config.require("iapClientId")
iap_client_secret = config.require_secret("iapClientSecret")

protect = pulumi.ResourceOptions(protect=True)


def protected(**kwargs) -> pulumi.ResourceOptions:
    return pulumi.ResourceOptions(protect=True, **kwargs)


# ───────────────────────── 네트워크 ─────────────────────────

vpc = gcp.compute.Network(
    "finminer-vpc",
    name="finminer-vpc",
    description="finminer 전용 네트워크",
    auto_create_subnetworks=False,
    routing_mode="REGIONAL",
    mtu=1460,
    bgp_best_path_selection_mode="LEGACY",
    deletion_policy="DELETE",
    opts=protect,
)

subnet = gcp.compute.Subnetwork(
    "finminer-seoul",
    name="finminer-seoul",
    network=vpc.self_link,
    region=region,
    ip_cidr_range="10.10.0.0/24",
    # 외부 IP 없는 VM이 NAT를 거치지 않고 구글 API(GCS 백업, 로그, 모니터링)에 접근
    private_ip_google_access=True,
    purpose="PRIVATE",
    stack_type="IPV4_ONLY",
    private_ipv6_google_access="DISABLE_GOOGLE_ACCESS",
    deletion_policy="DELETE",
    opts=protect,
)

# 인그레스 허용 규칙 1: IAP 대역에서 오는 SSH만 (규칙 2는 아래 웹 로드밸런서 헬스체크·프록시 대역)
iap_ssh = gcp.compute.Firewall(
    "finminer-allow-iap-ssh",
    name="finminer-allow-iap-ssh",
    description="IAP  터널을 통한 SSH만 허용",
    network=vpc.self_link,
    direction="INGRESS",
    source_ranges=["35.235.240.0/20"],
    target_tags=["finminer"],
    allows=[{"protocol": "tcp", "ports": ["22"]}],
    deletion_policy="DELETE",
    opts=protect,
)

router = gcp.compute.Router(
    "finminer-router",
    name="finminer-router",
    description="finminer-router",
    network=vpc.self_link,
    region=region,
    deletion_policy="DELETE",
    opts=protect,
)

# VM에는 외부 IP가 없다. 밖으로 나가는 호출은 이 고정 IP로 나간다 (증권사 IP 등록 대비)
egress_ip = gcp.compute.Address(
    "finminer-egress-ip",
    name="finminer-egress-ip",
    region=region,
    network_tier="PREMIUM",
    deletion_policy="DELETE",
    opts=protect,
)

nat = gcp.compute.RouterNat(
    "finminer-nat",
    name="finminer-nat",
    router=router.name,
    region=region,
    nat_ip_allocate_option="MANUAL_ONLY",
    nat_ips=[egress_ip.self_link],
    source_subnetwork_ip_ranges_to_nat="ALL_SUBNETWORKS_ALL_IP_RANGES",
    endpoint_types=["ENDPOINT_TYPE_VM"],
    log_config={"enable": True, "filter": "ERRORS_ONLY"},
    # 기본값(VM당 포트 64개, TIME_WAIT 120초)이면 같은 목적지로 새 연결이 초당 약 0.5개가 한계 (#141).
    # DART는 응답마다 연결을 끊어 호출마다 포트를 쓰므로, 초당 1건에도 포트가 바닥나 NAT가 연결을 버렸다
    # (ConnectTimeout, NAT 로그 allocation_status=DROPPED). VM이 1대라 NAT IP 하나의 포트를 넉넉히 준다
    min_ports_per_vm=4096,
    tcp_time_wait_timeout_sec=30,
    deletion_policy="DELETE",
    opts=protect,
)

# ───────────────────────── 권한 ─────────────────────────

vm_sa = gcp.serviceaccount.Account(
    "finminer-vm",
    account_id="finminer-vm",
    display_name="finminer-vm",
    description="finmiver VM 실행용",
    deletion_policy="DELETE",
    opts=protect,
)
vm_sa_member = pulumi.Output.concat("serviceAccount:", vm_sa.email)

for name, role in [
    ("finminer-vm-log-writer", "roles/logging.logWriter"),
    ("finminer-vm-metric-writer", "roles/monitoring.metricWriter"),
]:
    gcp.projects.IAMMember(name, project=project, role=role, member=vm_sa_member, opts=protect)

# ───────────────────────── 스냅샷 일정 ─────────────────────────

# 데이터 디스크용: 19:00 UTC(= 04:00 KST, 03:30 pg_dump 다음), 7일, 서울 리전 저장.
# guest_flush는 끈다. 켜면 VM에 guest flush 구성이 없어 매일 실패한다 (#67, 12-18~21 스냅샷 0개).
# 스냅샷 일정은 생성 후 수정할 수 없으므로 설정을 바꾸려면 새 이름으로 만들고 연결을 옮긴다.
daily_snapshot = gcp.compute.ResourcePolicy(
    "finminer-data-daily",
    name="finminer-data-daily",
    region=region,
    snapshot_schedule_policy={
        "schedule": {"daily_schedule": {"days_in_cycle": 1, "start_time": "19:00"}},
        "retention_policy": {
            "max_retention_days": 7,
            "on_source_disk_delete": "KEEP_AUTO_SNAPSHOTS",
        },
        "snapshot_properties": {"guest_flush": False, "storage_locations": region},
    },
    deletion_policy="DELETE",
    opts=protect,
)

# 부팅 디스크용. VM 생성 시 콘솔이 자동으로 붙인 기본 일정: 20:00 UTC(= 05:00 KST), 14일
boot_snapshot = gcp.compute.ResourcePolicy(
    "default-schedule-1",
    name="default-schedule-1",
    region=region,
    snapshot_schedule_policy={
        "schedule": {"daily_schedule": {"days_in_cycle": 1, "start_time": "20:00"}},
        "retention_policy": {"max_retention_days": 14},
        "snapshot_properties": {"guest_flush": False},
    },
    deletion_policy="DELETE",
    opts=protect,
)

# ───────────────────────── 디스크·VM ─────────────────────────

UBUNTU_IMAGE = (
    "https://www.googleapis.com/compute/beta/projects/ubuntu-os-cloud/global/images/"
    "ubuntu-2404-noble-amd64-v20261217"
)
BOOT_GUEST_OS_FEATURES = [
    "GVNIC", "IDPF", "SEV_CAPABLE", "SEV_LIVE_MIGRATABLE", "SEV_LIVE_MIGRATABLE_V2",
    "SEV_SNP_CAPABLE", "SNP_SVSM_CAPABLE", "SUSPEND_SAFE_FPR", "TDX_CAPABLE",
    "UEFI_COMPATIBLE", "VIRTIO_SCSI_MULTIQUEUE",
]

boot_disk = gcp.compute.Disk(
    "boot-disk",
    name="finminer-dev",
    zone=zone,
    type="pd-balanced",
    size=30,
    image=UBUNTU_IMAGE,
    licenses=["https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/licenses/ubuntu-2404-lts"],
    guest_os_features=[{"type": t} for t in BOOT_GUEST_OS_FEATURES],
    physical_block_size_bytes=4096,
    resource_policies=[boot_snapshot.self_link],
    deletion_policy="DELETE",
    # 이미지가 바뀌면 디스크가 교체(삭제 후 재생성)되므로 이미지 변경은 무시
    opts=protected(ignore_changes=["image"]),
)

# PostgreSQL·Docker 데이터 (VM에서 /mnt/data). 1분봉 적재 전 증설 필요
data_disk = gcp.compute.Disk(
    "data-disk",
    name="data-disk",
    zone=zone,
    type="pd-balanced",
    size=30,
    physical_block_size_bytes=4096,
    deletion_policy="DELETE",
    # 스냅샷 일정 연결은 아래 DiskResourcePolicyAttachment로만 관리한다.
    # 디스크의 resource_policies를 직접 바꾸면 디스크 교체(데이터 삭제)로 이어질 수 있다.
    opts=protected(ignore_changes=["resourcePolicies"]),
)

# 디스크에는 스냅샷 일정을 하나만 붙일 수 있으므로, 일정을 바꿀 때는 기존 연결을 먼저 지운다
gcp.compute.DiskResourcePolicyAttachment(
    "data-disk-finminer-daily",
    disk=data_disk.name,
    name=daily_snapshot.name,
    zone=zone,
    deletion_policy="DELETE",
    opts=protected(delete_before_replace=True),
)
gcp.compute.DiskResourcePolicyAttachment(
    "boot-disk-default-schedule",
    disk=boot_disk.name,
    name=boot_snapshot.name,
    zone=zone,
    deletion_policy="DELETE",
    opts=protect,
)

# ───────────────────────── VM 자동 시작·종료 (#97) ─────────────────────────

# 수집은 거래일 낮·저녁에만 한다 (07:30 종목 마스터, 18:30 일봉·수급, 20:30 백업, 21:00 실패 재수집).
# 평일 06:00에 켜고 매일 21:30에 끈다 → 24시간 대비 약 46% 가동. 주말에 손으로 켜도 그날 밤 꺼진다.
# 긴 백필을 돌릴 때는 아래 연결을 잠시 빼거나 종료 시각을 미룬다 (docs/deploy.md).
vm_schedule = gcp.compute.ResourcePolicy(
    "finminer-dev-schedule",
    name="finminer-dev-schedule",
    region=region,
    description="finminer-dev: 평일 06:00 시작, 매일 21:30 종료 (KST)",
    instance_schedule_policy={
        "vm_start_schedule": {"schedule": "0 6 * * 1-5"},
        "vm_stop_schedule": {"schedule": "30 21 * * *"},
        "time_zone": "Asia/Seoul",
    },
    opts=protect,
)

# 일정은 Compute Engine 서비스 에이전트가 실행한다. 이 VM 하나에만 시작·종료 권한을 준다 (프로젝트 전체 X)
project_number = gcp.organizations.get_project(project_id=project).number
vm_schedule_agent_iam = gcp.compute.InstanceIAMMember(
    "finminer-dev-schedule-agent",
    project=project,
    zone=zone,
    instance_name="finminer-dev",
    role="roles/compute.instanceAdmin.v1",
    member=f"serviceAccount:service-{project_number}@compute-system.iam.gserviceaccount.com",
    opts=protect,
)

vm = gcp.compute.Instance(
    "finminer-dev",
    name="finminer-dev",
    zone=zone,
    machine_type="e2-custom-2-6912",   # vCPU 2, 메모리 6.75GB (사용자가 콘솔에서 바꾼 사양에 코드를 맞춤, #141)
    tags=["finminer"],
    boot_disk={
        "device_name": "finminer-dev",
        "source": boot_disk.self_link,
        "guest_os_features": [
            "VIRTIO_SCSI_MULTIQUEUE", "SEV_CAPABLE", "SEV_SNP_CAPABLE", "SEV_LIVE_MIGRATABLE",
            "SEV_LIVE_MIGRATABLE_V2", "SNP_SVSM_CAPABLE", "IDPF", "TDX_CAPABLE",
            "SUSPEND_SAFE_FPR", "UEFI_COMPATIBLE", "GVNIC",
        ],
        "initialize_params": {
            "architecture": "X86_64",
            "image": UBUNTU_IMAGE,
            "size": 30,
            "type": "pd-balanced",
        },
    },
    attached_disks=[{"device_name": "data-disk", "source": data_disk.self_link}],
    # 외부 IP 없음 (access_configs 없음). 외부 호출은 Cloud NAT
    network_interfaces=[{
        "network": vpc.self_link,
        "subnetwork": subnet.self_link,
        "subnetwork_project": project,
        "stack_type": "IPV4_ONLY",
    }],
    metadata={"enable-oslogin": "TRUE", "enable-osconfig": "TRUE"},
    service_account={
        "email": vm_sa.email,
        "scopes": ["https://www.googleapis.com/auth/cloud-platform"],
    },
    scheduling={"provisioning_model": "STANDARD", "on_host_maintenance": "MIGRATE"},
    shielded_instance_config={"enable_secure_boot": True},
    reservation_affinity={"type": "ANY_RESERVATION"},
    key_revocation_action_type="NONE",
    deletion_protection=True,
    deletion_policy="DELETE",
    # 평일 06:00 시작, 매일 21:30 종료 (#97)
    # 2026-12-27 밤만 잠시 해제: DART 공시 남은 회사 수집 (#138). 같은 날 자기 전에 다시 연결한다
    # resource_policies=vm_schedule.self_link,
    # 부팅 이미지 변경은 VM 교체를 일으키므로 무시
    opts=protected(ignore_changes=["bootDisk.initializeParams.image"], depends_on=[vm_schedule_agent_iam]),
)

# ───────────────────────── 백업 버킷 ─────────────────────────

backup_bucket = gcp.storage.Bucket(
    "finminer-backup-bucket",
    name="finminer-backup-bucket",
    location="ASIA-NORTHEAST3",
    uniform_bucket_level_access=True,
    public_access_prevention="enforced",
    hierarchical_namespace={"enabled": False},
    lifecycle_rules=[{
        "action": {"type": "Delete"},
        "condition": {"age": 30, "with_state": "ANY"},
    }],
    encryption={
        "customer_managed_encryption_enforcement_config": {"restriction_mode": "NotRestricted"},
        "customer_supplied_encryption_enforcement_config": {"restriction_mode": "FullyRestricted"},
        "google_managed_encryption_enforcement_config": {"restriction_mode": "NotRestricted"},
    },
    deletion_policy="DELETE",
    opts=protect,
)

# VM은 올리기·읽기만. 삭제·덮어쓰기 권한 없음.
# objectViewer는 `gcloud storage cp`가 업로드 전에 조회(get)를 하기 때문에 필요
for name, role in [
    ("backup-object-creator", "roles/storage.objectCreator"),
    ("backup-object-viewer", "roles/storage.objectViewer"),
]:
    gcp.storage.BucketIAMMember(
        name,
        bucket=pulumi.Output.concat("b/", backup_bucket.name),
        role=role,
        member=vm_sa_member,
        opts=protect,
    )

# ───────────────────────── 알림 ─────────────────────────

# 알림 채널(이메일)은 개인정보라 코드로 관리하지 않고 ID만 참조한다
alert_channel = f"projects/{project}/notificationChannels/{alert_channel_id}"


def disk_usage_alert(resource_name: str, display_name: str, device: str, threshold: float, doc: str):
    """Ops Agent 디스크 사용률(%)이 5분 평균으로 threshold를 넘으면 이메일 알림."""
    return gcp.monitoring.AlertPolicy(
        resource_name,
        display_name=display_name,
        combiner="OR",
        conditions=[{
            "display_name": "VM Instance - Disk utilization",
            "condition_threshold": {
                "filter": (
                    'resource.type = "gce_instance" AND '
                    'metric.type = "agent.googleapis.com/disk/percent_used" AND '
                    f'(metric.labels.device = "{device}" AND metric.labels.state = "used")'
                ),
                "aggregations": [{"alignment_period": "300s", "per_series_aligner": "ALIGN_MEAN"}],
                "comparison": "COMPARISON_GT",
                "threshold_value": threshold,
                "duration": "300s",
                "trigger": {"count": 1},
            },
        }],
        alert_strategy={"notification_prompts": ["OPENED"]},
        documentation={"subject": display_name, "content": doc},
        notification_channels=[alert_channel],
        deletion_policy="DELETE",
        opts=protect,
    )


# 데이터 디스크(/mnt/data): PostgreSQL·Docker. 차면 DB 쓰기가 멈춘다
disk_usage_alert(
    "data-disk-usage-alert",
    display_name="finminer-disk-overlfow(70%)",
    device="/dev/sdb",
    threshold=70.0,
    doc="데이터 디스크 증설 : 콘솔에서 크기 변경 후 sudo resize2fs /dev/sdb",
)

# 부팅 디스크(/): OS·로그. 차면 SSH 접속과 패키지 업데이트가 실패한다
disk_usage_alert(
    "boot-disk-usage-alert",
    display_name="finminer-boot-disk(80%)",
    device="/dev/sda1",
    threshold=80.0,
    doc=(
        "부팅 디스크 정리: sudo journalctl --vacuum-size=200M, sudo apt-get clean, "
        "docker image prune. 부족하면 infra 코드에서 boot-disk size 증설"
    ),
)

# 예약 스냅샷이 실패하면 바로 안다 (#67: guest flush 오류로 3일간 조용히 실패했음)
gcp.monitoring.AlertPolicy(
    "snapshot-failure-alert",
    display_name="finminer-snapshot-failed",
    combiner="OR",
    conditions=[{
        "display_name": "Scheduled snapshot error log",
        "condition_matched_log": {
            "filter": (
                'protoPayload.methodName="ScheduledSnapshots" AND severity>=ERROR'
            ),
        },
    }],
    # 로그 기반 알림은 알림 빈도 제한이 필수. 같은 사건은 1시간에 한 번만, 하루 뒤 자동 종료
    alert_strategy={
        "notification_rate_limit": {"period": "3600s"},
        "auto_close": "86400s",
    },
    documentation={
        "subject": "finminer-snapshot-failed",
        "content": (
            "예약 스냅샷 실패. 로그 탐색기에서 protoPayload.methodName=\"ScheduledSnapshots\" 오류 메시지 확인. "
            "스냅샷 일정 설정 변경은 새 일정을 만들어 연결을 옮긴다 (일정은 수정 불가)."
        ),
    },
    notification_channels=[alert_channel],
    deletion_policy="DELETE",
    opts=protect,
)

# ───────────────────────── 웹 공개: HTTPS 로드밸런서 + IAP (#109) ─────────────────────────
#
# 브라우저 ─HTTPS─▶ 전역 외부 Application LB (고정 IP, Google 관리 인증서)
#   ─ IAP (iapMembers만 통과) ─▶ 백엔드: VM finminer-dev:8088 (gateway, Caddy) ─▶ web / api
# - VM에는 외부 IP가 없다. LB는 Google 내부망으로 VM 내부 IP:8088에 온다.
# - 방화벽은 Google LB 프록시·헬스체크 대역(130.211.0.0/22, 35.191.0.0/16)에서 8088만 허용.
# - 증권사 시세 재배포 방지: 약관 확인 전까지 IAP로 본인만 (CLAUDE.md 외부 데이터·약관).
# - 비용: 전달 규칙 시간당 과금이라 VM이 꺼져 있어도 24시간 나간다 (월 약 $18~, 확인 필요).
#   VM이 꺼진 시간(평일 21:30~06:00, 주말)에는 헬스체크 실패로 502.

iap_api = gcp.projects.Service(
    "iap-api",
    project=project,
    service="iap.googleapis.com",
    disable_on_destroy=False,
    opts=protect,
)

web_ip = gcp.compute.GlobalAddress(
    "finminer-web-ip",
    name="finminer-web-ip",
    description="finminer 웹 로드밸런서 고정 IP (DNS A 레코드가 가리킴)",
    opts=protect,
)

lb_health_check_fw = gcp.compute.Firewall(
    "finminer-allow-lb-gateway",
    name="finminer-allow-lb-gateway",
    description="Google 로드밸런서 프록시·헬스체크 → gateway(8088)만 허용",
    network=vpc.self_link,
    direction="INGRESS",
    source_ranges=["130.211.0.0/22", "35.191.0.0/16"],
    target_tags=["finminer"],
    allows=[{"protocol": "tcp", "ports": ["8088"]}],
    deletion_policy="DELETE",
    opts=protect,
)

web_group = gcp.compute.InstanceGroup(
    "finminer-web-group",
    name="finminer-web-group",
    description="웹 로드밸런서 백엔드 (VM 1대)",
    zone=zone,
    network=vpc.self_link,
    instances=[vm.self_link],
    named_ports=[{"name": "http", "port": 8088}],
    opts=protect,
)

web_health_check = gcp.compute.HealthCheck(
    "finminer-web-health",
    name="finminer-web-health",
    description="gateway /healthz",
    check_interval_sec=10,
    timeout_sec=5,
    healthy_threshold=2,
    unhealthy_threshold=3,
    http_health_check={"port": 8088, "request_path": "/healthz"},
    log_config={"enable": False},
    opts=protect,
)

web_backend = gcp.compute.BackendService(
    "finminer-web-backend",
    name="finminer-web-backend",
    description="finminer gateway (IAP)",
    load_balancing_scheme="EXTERNAL_MANAGED",
    protocol="HTTP",
    port_name="http",
    timeout_sec=30,
    health_checks=web_health_check.id,
    backends=[{"group": web_group.self_link, "balancing_mode": "UTILIZATION", "capacity_scaler": 1.0}],
    iap={
        "enabled": True,
        "oauth2_client_id": iap_client_id,
        "oauth2_client_secret": iap_client_secret,
    },
    log_config={"enable": True, "sample_rate": 1.0},
    opts=protected(depends_on=[iap_api]),
)

# IAP 통과 권한: 이 백엔드에만 (프로젝트 전체 X)
for i, member in enumerate(iap_members):
    gcp.iap.WebBackendServiceIamMember(
        f"finminer-web-iap-{i}",
        project=project,
        web_backend_service=web_backend.name,
        role="roles/iap.httpsResourceAccessor",
        member=member,
        opts=protect,
    )

web_cert = gcp.compute.ManagedSslCertificate(
    "finminer-web-cert",
    name="finminer-web-cert",
    managed={"domains": [web_domain]},
    opts=protect,
)

web_url_map = gcp.compute.URLMap(
    "finminer-web-urlmap",
    name="finminer-web-urlmap",
    default_service=web_backend.id,
    opts=protect,
)

web_https_proxy = gcp.compute.TargetHttpsProxy(
    "finminer-web-https-proxy",
    name="finminer-web-https-proxy",
    url_map=web_url_map.id,
    ssl_certificates=[web_cert.id],
    opts=protect,
)

gcp.compute.GlobalForwardingRule(
    "finminer-web-https",
    name="finminer-web-https",
    load_balancing_scheme="EXTERNAL_MANAGED",
    ip_address=web_ip.address,
    port_range="443",
    target=web_https_proxy.id,
    opts=protect,
)

# http:// → https:// 리다이렉트
web_redirect_map = gcp.compute.URLMap(
    "finminer-web-redirect",
    name="finminer-web-redirect",
    default_url_redirect={"https_redirect": True, "strip_query": False, "redirect_response_code": "MOVED_PERMANENTLY_DEFAULT"},
    opts=protect,
)

web_http_proxy = gcp.compute.TargetHttpProxy(
    "finminer-web-http-proxy",
    name="finminer-web-http-proxy",
    url_map=web_redirect_map.id,
    opts=protect,
)

gcp.compute.GlobalForwardingRule(
    "finminer-web-http",
    name="finminer-web-http",
    load_balancing_scheme="EXTERNAL_MANAGED",
    ip_address=web_ip.address,
    port_range="80",
    target=web_http_proxy.id,
    opts=protect,
)

pulumi.export("vm_name", vm.name)
pulumi.export("egress_ip", egress_ip.address)
pulumi.export("web_ip", web_ip.address)

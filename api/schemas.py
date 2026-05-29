from datetime import datetime

from pydantic import BaseModel, ConfigDict


class StockOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    market: str
    shcode: str
    hname: str
    expcode: str
    etfchk: str
    nxt_chk: str
    updated_at: datetime


class FinancialRankOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    market_gubun: str
    rank_gubun1: str
    rank: int
    shcode: str
    hname: str
    salesgrowth: float | None
    operatingincomegrowt: float | None
    ordinaryincomegrowth: float | None
    liabilitytoequity: float | None
    enterpriseratio: float | None
    eps: float | None
    bps: float | None
    roe: float | None
    per: float | None
    pbr: float | None
    peg: float | None
    collected_at: datetime


class CollectRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tr_cd: str
    gubun: str
    market: str
    row_count: int
    elapsed_sec: float
    success: bool
    error: str | None
    json_path: str | None
    created_at: datetime
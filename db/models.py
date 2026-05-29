from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Stock(Base):
    __tablename__ = "stocks"

    market: Mapped[str] = mapped_column(String(16), primary_key=True)
    shcode: Mapped[str] = mapped_column(String(16), primary_key=True)
    hname: Mapped[str] = mapped_column(String(80), default="")
    expcode: Mapped[str] = mapped_column(String(32), default="")
    etfchk: Mapped[str] = mapped_column(String(4), default="")
    nxt_chk: Mapped[str] = mapped_column(String(4), default="")
    filler: Mapped[str] = mapped_column(String(16), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class FinancialRank(Base):
    __tablename__ = "financial_ranks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    market_gubun: Mapped[str] = mapped_column(String(4), index=True)
    rank_gubun1: Mapped[str] = mapped_column(String(4), index=True)
    rank: Mapped[int] = mapped_column(Integer, default=0)
    shcode: Mapped[str] = mapped_column(String(16), index=True)
    hname: Mapped[str] = mapped_column(String(80), default="")
    salesgrowth: Mapped[float | None] = mapped_column(Float, nullable=True)
    operatingincomegrowt: Mapped[float | None] = mapped_column(Float, nullable=True)
    ordinaryincomegrowth: Mapped[float | None] = mapped_column(Float, nullable=True)
    liabilitytoequity: Mapped[float | None] = mapped_column(Float, nullable=True)
    enterpriseratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    roe: Mapped[float | None] = mapped_column(Float, nullable=True)
    per: Mapped[float | None] = mapped_column(Float, nullable=True)
    pbr: Mapped[float | None] = mapped_column(Float, nullable=True)
    peg: Mapped[float | None] = mapped_column(Float, nullable=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class CollectRun(Base):
    __tablename__ = "collect_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tr_cd: Mapped[str] = mapped_column(String(16), default="t9945")
    gubun: Mapped[str] = mapped_column(String(4))
    market: Mapped[str] = mapped_column(String(16))
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    elapsed_sec: Mapped[float] = mapped_column(Float, default=0.0)
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    json_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

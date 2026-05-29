from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from api.deps import get_db
from api.schemas import CollectRunOut, FinancialRankOut, StockOut
from db import repository

load_dotenv()

app = FastAPI(title="finminer API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/stocks", response_model=list[StockOut])
def get_stocks(
    market: str | None = Query(None, description="KOSPI 또는 KOSDAQ"),
    q: str | None = Query(None, description="종목명·코드 검색"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> list[StockOut]:
    return repository.list_stocks(db, market=market, q=q, limit=limit, offset=offset)


@app.get("/api/stocks/{shcode}", response_model=StockOut)
def get_stock(
    shcode: str,
    market: str = Query(..., description="KOSPI 또는 KOSDAQ"),
    db: Session = Depends(get_db),
) -> StockOut:
    stock = repository.get_stock(db, market=market, shcode=shcode)
    if stock is None:
        raise HTTPException(status_code=404, detail="stock not found")
    return stock


@app.get("/api/collect-runs", response_model=list[CollectRunOut])
def get_collect_runs(
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[CollectRunOut]:
    return repository.list_collect_runs(db, limit=limit)


@app.get("/api/financial-ranks", response_model=list[FinancialRankOut])
def get_financial_ranks(
    market_gubun: str | None = Query(None, description="0=전체, 1=코스피, 2=코스닥"),
    rank_gubun1: str | None = Query(None, description="순위 기준 (1~9, a, b)"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> list[FinancialRankOut]:
    return repository.list_financial_ranks(
        db,
        market_gubun=market_gubun,
        rank_gubun1=rank_gubun1,
        limit=limit,
        offset=offset,
    )

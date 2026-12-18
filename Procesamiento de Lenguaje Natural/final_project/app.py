"""Product search demo server.

Run from final_project:  uv run uvicorn app:app
The first run builds `cache/` (about 6 minutes); after that it starts in about 10 seconds.
"""

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from product_details import ProductDetails
from search_engine import SearchEngine, load_queries
from suggestions import Suggester

STATIC = Path(__file__).parent / "static"
state = {}


@asynccontextmanager
async def lifespan(app):
    engine = SearchEngine()
    state["engine"] = engine
    state["suggester"] = Suggester(engine.products["product_title"].fillna("").tolist(), load_queries())
    state["details"] = ProductDetails()
    yield
    state.clear()


app = FastAPI(title="Buscador de productos", lifespan=lifespan)


@app.get("/api/suggest")
def suggest(q: str = "", k: int = Query(8, ge=1, le=20)):
    return {"suggestions": state["suggester"].suggest(q, k)}


@app.get("/api/search")
def search(q: str, expansion: bool = True, k: int = Query(20, ge=1, le=100)):
    start = time.perf_counter()
    terms, results = state["engine"].search(q, k=k, expansion=expansion)
    details = state["details"].get(results["row"])
    elapsed_ms = (time.perf_counter() - start) * 1000
    return {
        "query": q,
        "expansion": expansion,
        "terms": [{"word": word, "weight": round(weight, 2), "expanded": weight < 1} for word, weight in terms.items()],
        "results": [
            {
                "product_id": product.product_id,
                "title": product.product_title,
                "brand": product.product_brand if isinstance(product.product_brand, str) and product.product_brand else None,
                "color": details[product.row]["color"],
                "description": details[product.row]["description"],
                "bullet_points": details[product.row]["bullet_points"],
                "score": round(float(product.score), 2),
            }
            for product in results.itertuples()
        ],
        "elapsed_ms": round(elapsed_ms),
    }


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")

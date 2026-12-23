"""SeekDB 语义检索层：商品文本 -> 向量 -> 相似商品，再回表取业务字段。

设计要点：
1. 集合 id 直接使用 product.id，保证与 MySQL 主键一一对应；
2. 商品新增/修改时 upsert，删除时 delete，避免检索到已失效商品；
3. 检索只返回候选 ID 与相似度，真正的价格/类别/库存/权限过滤仍由 MySQL 完成。
"""
import threading
from typing import Any, Iterable

import pyseekdb
from pyseekdb.client.embedding_function import (
    Documents,
    EmbeddingFunction,
    EmbeddingFunctionRegistry,
    Embeddings,
)
from pyseekdb.utils.embedding_functions import MnnEmbeddingFunction

from config import Config

COLLECTION_NAME = "product_semantic"
ZH_MODEL_NAME = "bge-small-zh-v1.5"
ZH_HF_MODEL_ID = "Xenova/bge-small-zh-v1.5"
ZH_DIMENSION = 512

_lock = threading.Lock()
_client = None
_collection = None


class BgeZhEmbeddingFunction(EmbeddingFunction[Documents]):
    """中文语义向量函数：使用 bge-small-zh-v1.5 (MNN) 替代默认英文模型。"""

    def __init__(self) -> None:
        self._backend = MnnEmbeddingFunction(
            model_name=ZH_MODEL_NAME,
            hf_model_id=ZH_HF_MODEL_ID,
            dimension=ZH_DIMENSION,
        )

    @property
    def dimension(self) -> int:
        return ZH_DIMENSION

    def __call__(self, documents: Documents) -> Embeddings:
        if isinstance(documents, str):
            documents = [documents]
        return self._backend(documents)

    @staticmethod
    def name() -> str:
        return "bge_zh_mnn"

    def get_config(self) -> dict[str, Any]:
        return {}

    @staticmethod
    def build_from_config(_config: dict[str, Any]) -> "BgeZhEmbeddingFunction":
        return BgeZhEmbeddingFunction()


EmbeddingFunctionRegistry.register(BgeZhEmbeddingFunction)


def _get_client():
    global _client
    if _client is None:
        _client = pyseekdb.Client(path=Config.SEEKDB_PATH)
    return _client


def get_collection():
    """惰性初始化嵌入式 SeekDB（首次调用会加载 Embedding 模型，耗时较长）。"""
    global _collection
    if _collection is None:
        with _lock:
            if _collection is None:
                client = _get_client()
                ef = BgeZhEmbeddingFunction()
                col = client.get_or_create_collection(
                    name=COLLECTION_NAME,
                    embedding_function=ef,
                )
                # 若旧索引由默认 384 维英文模型创建，自动重建为 512 维中文集合
                if getattr(col, "dimension", ZH_DIMENSION) != ZH_DIMENSION:
                    client.delete_collection(COLLECTION_NAME)
                    col = client.create_collection(
                        name=COLLECTION_NAME,
                        embedding_function=ef,
                    )
                _collection = col
    return _collection


def build_document(name: str, description: str, category: str, supplier: str) -> str:
    """把商品业务字段拼成用于向量化的文本。"""
    parts = [name, category or "", supplier or "", description or ""]
    return " ".join(p.strip() for p in parts if p and p.strip())


def upsert_product(product, category_name: str = "", supplier_name: str = "") -> None:
    doc = build_document(product.name, product.description or "", category_name, supplier_name)
    get_collection().upsert(ids=[str(product.id)], documents=[doc])


def delete_product(product_id: int) -> None:
    get_collection().delete(ids=[str(product_id)])


def rebuild(products: Iterable) -> int:
    """全量重建索引（初始化数据或修复不一致时使用）。"""
    global _collection
    with _lock:
        client = _get_client()
        if client.has_collection(COLLECTION_NAME):
            client.delete_collection(COLLECTION_NAME)
        _collection = client.create_collection(
            name=COLLECTION_NAME,
            embedding_function=BgeZhEmbeddingFunction(),
        )
        col = _collection
    ids, docs = [], []
    for p in products:
        ids.append(str(p.id))
        docs.append(
            build_document(
                p.name,
                p.description or "",
                getattr(getattr(p, "category", None), "name", "") or "",
                getattr(getattr(p, "supplier", None), "name", "") or "",
            )
        )
    if ids:
        col.upsert(ids=ids, documents=docs)
    return len(ids)


def semantic_search(query: str, top_k: int = 8) -> list[dict]:
    """返回 [{'product_id': int, 'score': float, 'document': str}]，score 越大越相似。"""
    col = get_collection()
    if col.count() == 0:
        return []
    res = col.query(query_texts=[query], n_results=top_k)
    ids = (res.get("ids") or [[]])[0]
    distances = (res.get("distances") or [[]])[0]
    documents = (res.get("documents") or [[]])[0]
    out = []
    for i, pid in enumerate(ids):
        dist = distances[i] if i < len(distances) else None
        score = max(0.0, 1.0 - float(dist)) if dist is not None else 0.0
        out.append(
            {
                "product_id": int(pid),
                "score": round(score, 4),
                "document": documents[i] if i < len(documents) else "",
            }
        )
    return out

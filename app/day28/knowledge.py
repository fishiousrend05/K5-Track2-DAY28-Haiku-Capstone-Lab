"""Tài liệu chính sách trong Qdrant: cắt đoạn, embed qua LiteLLM alias `embed`, tìm kiếm có lọc vai trò.

Dùng chung cho pipeline (docs_embed) và mcp-knowledge (search_documents / get_document).
    python -m day28.knowledge "Ai được phê duyệt hạn mức tín dụng?" --role viewer
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid

import httpx

from .common.settings import env

COLLECTION = "docs"
DIM = 384
CHUNK_CHARS = 320          # ~85 token tiếng Việt + tiêu đề: dưới giới hạn 128 token của MiniLM/TEI (đo: 633 ký tự = 166 token)
ROLE_LEVELS = {"viewer": ["viewer"], "analyst": ["viewer", "analyst"], "admin": ["viewer", "analyst", "admin"],
               "research": ["viewer"]}       # research-agent chỉ thấy tài liệu công khai (tối thiểu quyền)
_NS = uuid.uuid5(uuid.NAMESPACE_URL, "vin-day28/docs")


def allowed_roles(role: str) -> list[str]:
    if role not in ROLE_LEVELS:
        raise ValueError(f"vai trò không hợp lệ: {role}")
    return ROLE_LEVELS[role]


def chunk(title: str, content: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Cắt theo câu thành đoạn <= max_chars, mỗi đoạn mở đầu bằng tiêu đề để giữ ngữ cảnh."""
    parts: list[str] = []
    for s in re.split(r"(?<=[.;:!?])\s+", content.strip()):
        while len(s) > max_chars:                           # câu quá dài: cắt ở khoảng trắng
            cut = s.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            parts.append(s[:cut].strip())
            s = s[cut:].strip()
        if s:
            parts.append(s)
    chunks, buf = [], ""
    for p in parts:
        if buf and len(buf) + 1 + len(p) > max_chars:
            chunks.append(buf)
            buf = p
        else:
            buf = f"{buf} {p}".strip()
    if buf:
        chunks.append(buf)
    return [f"{title}. {c}" for c in chunks]


def point_id(doc_id: str, n: int) -> str:
    return str(uuid.uuid5(_NS, f"{doc_id}#{n}"))


# ------------------------------------------------------------------ clients
def _qdrant() -> httpx.Client:
    return httpx.Client(base_url=env("QDRANT_URL", "http://qdrant:6333"),
                        headers={"api-key": env("QDRANT_API_KEY")}, timeout=30)


def embed(texts: list[str], key_env: str = "LITELLM_KEY") -> list[list[float]]:
    out: list[list[float]] = []
    with httpx.Client(base_url=env("LITELLM_URL", "http://litellm:4000"), timeout=60,
                      headers={"Authorization": f"Bearer {env(key_env)}"}) as c:
        for i in range(0, len(texts), 16):
            r = c.post("/v1/embeddings", json={"model": "embed", "input": texts[i:i + 16]})
            r.raise_for_status()
            vecs = [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
            for v in vecs:
                if len(v) != DIM:
                    raise RuntimeError(f"embedding {len(v)} chiều, cần {DIM}")
            out += vecs
    return out


def ensure_collection(q: httpx.Client) -> bool:
    """Tạo collection nếu chưa có. Trả True nếu vừa tạo."""
    if q.get(f"/collections/{COLLECTION}").status_code == 200:
        return False
    q.put(f"/collections/{COLLECTION}", json={"vectors": {"size": DIM, "distance": "Cosine"}}).raise_for_status()
    for field, schema in (("doc_id", "keyword"), ("category", "keyword"), ("min_role", "keyword"),
                          ("revision", "keyword"), ("chunk_no", "integer")):
        q.put(f"/collections/{COLLECTION}/index?wait=true",
              json={"field_name": field, "field_schema": schema}).raise_for_status()
    return True


def indexed_docs(q: httpx.Client) -> int:
    """Số tài liệu (đếm chunk 0) đang có trong Qdrant; -1 nếu chưa có collection."""
    if q.get(f"/collections/{COLLECTION}").status_code != 200:
        return -1
    r = q.post(f"/collections/{COLLECTION}/points/count",
               json={"filter": {"must": [{"key": "chunk_no", "match": {"value": 0}}]}, "exact": True})
    r.raise_for_status()
    return r.json()["result"]["count"]


def index_documents(docs: list[dict]) -> dict:
    """Upsert mọi đoạn của docs, rồi xóa điểm cũ (tài liệu đã xóa hoặc revision cũ)."""
    chunks, payloads, ids = [], [], []
    for d in docs:
        for n, text in enumerate(chunk(d["title"], d["content"])):
            chunks.append(text)
            ids.append(point_id(d["doc_id"], n))
            payloads.append({"doc_id": d["doc_id"], "title": d["title"], "category": d["category"],
                             "min_role": d["min_role"], "revision": d["revision"], "chunk_no": n,
                             "text": text, "content": d["content"]})
    vectors = embed(chunks) if chunks else []
    with _qdrant() as q:
        ensure_collection(q)
        for i in range(0, len(ids), 64):
            pts = [{"id": ids[j], "vector": vectors[j], "payload": payloads[j]} for j in range(i, min(i + 64, len(ids)))]
            q.put(f"/collections/{COLLECTION}/points?wait=true", json={"points": pts}).raise_for_status()
        revisions = sorted({d["revision"] for d in docs})
        q.post(f"/collections/{COLLECTION}/points/delete?wait=true",
               json={"filter": {"must_not": [{"key": "revision", "match": {"any": revisions}}]}}).raise_for_status()
        n_docs = indexed_docs(q)
    return {"documents": len(docs), "chunks": len(chunks), "indexed_documents": n_docs,
            "max_chunk_chars": max((len(c) for c in chunks), default=0)}


def search(query: str, role: str, top_k: int = 4, category: str | None = None,
           key_env: str = "LITELLM_KEY") -> list[dict]:
    """Tìm tài liệu; lọc min_role NGAY TRONG truy vấn Qdrant (không lọc sau). Gom theo doc_id."""
    top_k = max(1, min(int(top_k), 10))
    must = [{"key": "min_role", "match": {"any": allowed_roles(role)}}]
    if category:
        must.append({"key": "category", "match": {"value": category}})
    vec = embed([query], key_env)[0]
    with _qdrant() as q:
        r = q.post(f"/collections/{COLLECTION}/points/query",
                   json={"query": vec, "limit": top_k * 4, "filter": {"must": must}, "with_payload": True})
        r.raise_for_status()
    best: dict[str, dict] = {}
    for p in r.json()["result"]["points"]:
        pl = p["payload"]
        if pl["doc_id"] not in best or p["score"] > best[pl["doc_id"]]["score"]:
            best[pl["doc_id"]] = {"doc_id": pl["doc_id"], "title": pl["title"], "category": pl["category"],
                                  "min_role": pl["min_role"], "score": round(p["score"], 4), "snippet": pl["text"]}
    return sorted(best.values(), key=lambda d: -d["score"])[:top_k]


def get_document(doc_id: str, role: str) -> dict | None:
    with _qdrant() as q:
        r = q.post(f"/collections/{COLLECTION}/points/scroll", json={
            "filter": {"must": [{"key": "doc_id", "match": {"value": doc_id}},
                                {"key": "chunk_no", "match": {"value": 0}},
                                {"key": "min_role", "match": {"any": allowed_roles(role)}}]},
            "limit": 1, "with_payload": True})
        r.raise_for_status()
    pts = r.json()["result"]["points"]
    if not pts:
        return None
    pl = pts[0]["payload"]
    return {k: pl[k] for k in ("doc_id", "title", "category", "min_role", "content")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--role", default="viewer")
    ap.add_argument("--top-k", type=int, default=4)
    ap.add_argument("--category")
    a = ap.parse_args(argv)
    print(json.dumps(search(a.query, a.role, a.top_k, a.category), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

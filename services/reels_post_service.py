"""
Video Posting & Facebook Reels Manager (ported from VSO_ai, minus Flow image gen).

- Uses the shared output folder (`batch_service.get_output_dir()`) as the Video Library.
- Stores each clip's metadata in a sidecar `.json` next to the `.mp4`.
- Generates Thai Facebook Reel captions via OpenRouter / Google Gemini API (or clean fallback).
- Publishes / schedules Reels to Facebook Pages via Meta Graph API v21.0 (3-phase upload).
- Moves posted clips to `trash/` (auto-purged after 24h) or deletes immediately per settings.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from services import batch_service, shopee_service
from services.paths import DATA_DIR
from services.video_studio_service import (
    GEMINI_TEXT_MODELS,
    OPENROUTER_TEXT_MODELS,
    pick_rotated_keys,
    pick_rotated_openrouter_keys,
)

GRAPH_VERSION = "v21.0"
TRASH_DIR_NAME = "trash"
TRASH_TTL_SEC = 24 * 60 * 60
REELS_CONFIG_PATH = DATA_DIR / "reels_config.json"

DEFAULT_CAPTION_PROMPT = """☀️🔋 ผลิตไฟใช้เอง รับประกัน 10 ปี! แผงโซล่าเซลล์ เริ่ม ฿1,198
👉 สั่งเลย: https://s.shopee.co.th/5AuNUjrt1q
แผงโซล่าเซลล์ พลังงานแสงอาทิตย์ 18V สายยาว 5 เมตร 🔥
✅ รับประกัน 10 ปี
✅ มีกำลัง 300W – 2000W
✅ มีแบบพร้อมตัวควบคุม
✅ รีวิว ⭐ 4.8 จาก 14 รีวิว | ขายแล้ว 41 ชิ้น
💰 ราคาลดพิเศษ ฿1,198 (จาก ฿3,254)
🚚 พร้อมส่ง | 💵 เก็บเงินปลายทางได้
#แผงโซล่าเซลล์ #โซล่าเซลล์ #พลังงานแสงอาทิตย์ #ประหยัดไฟ #ShopeeTH #ของดีบอกต่อ"""

_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_LIVE_STATUS: Dict[str, Any] = {
    "active": False,
    "message": "",
    "total": 0,
    "done": 0,
    "failed": 0,
    "updatedAt": 0,
}
_ACTIVE_TASKS: set[asyncio.Task] = set()


# ---------------------------------------------------------------------------
# Config & Page Persistence
# ---------------------------------------------------------------------------

def _default_config() -> Dict[str, Any]:
    return {
        "fbPages": [],
        "fbIntervalMinutes": 0,
        "fbAfterPost": "trash",
        "autoAssignPages": False,
        "aiLabel": False,
        "captionPrompt": DEFAULT_CAPTION_PROMPT,
        "postedHistory": [],
    }


def load_reels_config() -> Dict[str, Any]:
    cfg = _default_config()
    if REELS_CONFIG_PATH.exists():
        try:
            raw = json.loads(REELS_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    if not isinstance(cfg.get("fbPages"), list):
        cfg["fbPages"] = []
    if not isinstance(cfg.get("postedHistory"), list):
        cfg["postedHistory"] = []
    raw_interval = cfg.get("fbIntervalMinutes")
    cfg["fbIntervalMinutes"] = max(0, min(1440, int(raw_interval if raw_interval is not None else 0)))
    cfg["fbAfterPost"] = "delete" if cfg.get("fbAfterPost") == "delete" else "trash"
    cfg["autoAssignPages"] = bool(cfg.get("autoAssignPages", False))
    cfg["aiLabel"] = bool(cfg.get("aiLabel", False))
    if not (cfg.get("captionPrompt") or "").strip():
        cfg["captionPrompt"] = DEFAULT_CAPTION_PROMPT
    return cfg


def save_reels_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = REELS_CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REELS_CONFIG_PATH)
    return cfg


def _public_pages(pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for p in pages:
        tok = str(p.get("token") or "")
        masked = f"{tok[:8]}...{tok[-4:]}" if len(tok) > 14 else ("••••" if tok else "")
        out.append({
            "id": str(p.get("id") or ""),
            "name": str(p.get("name") or p.get("id") or ""),
            "tokenMasked": masked,
            "hasToken": bool(tok),
            "tokenUpdatedAt": int(p.get("tokenUpdatedAt") or 0),
            "disabled": bool(p.get("disabled", False)),
        })
    return out


def _active_pages(cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    c = cfg or load_reels_config()
    return [p for p in c.get("fbPages", []) if p.get("id") and not p.get("disabled")]


def _find_page(page_id: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    c = cfg or load_reels_config()
    pid = str(page_id or "").strip()
    for p in c.get("fbPages", []):
        if str(p.get("id") or "") == pid:
            return p
    return None


# ---------------------------------------------------------------------------
# Sidecar JSON & Library Folder Helpers
# ---------------------------------------------------------------------------

def _output_dir() -> Path:
    d = batch_service.get_output_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_filename(name: str, default: str = "video") -> str:
    clean = _SAFE_NAME_RE.sub("_", str(name or "").strip()).strip(". ")
    return clean[:120] or default


def _unique_stem(folder: Path, base_name: str) -> str:
    stem = _safe_filename(re.sub(r"\.mp4$", "", base_name, flags=re.I))
    candidate = stem
    n = 1
    while (folder / f"{candidate}.mp4").exists() or (folder / f"{candidate}.json").exists():
        n += 1
        candidate = f"{stem} ({n})"
    return candidate


def _read_meta(json_path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_meta(json_path: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    tmp = json_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(json_path)
    return meta


def _resolve_clip_json(json_file: str) -> Tuple[Path, Path, Dict[str, Any]]:
    folder = _output_dir().resolve()
    name = Path(str(json_file or "")).name
    if not name or not name.lower().endswith(".json"):
        raise ValueError("ชื่อไฟล์เมตาไม่ถูกต้อง")
    jp = (folder / name).resolve()
    if jp.parent != folder or not jp.exists():
        raise FileNotFoundError(f"ไม่พบไฟล์ข้อมูลคลิป: {name}")
    meta = _read_meta(jp)
    if not meta:
        raise ValueError(f"อ่านไฟล์เมตาไม่ได้: {name}")
    vname = Path(str(meta.get("videoFile") or name[:-5] + ".mp4")).name
    vp = (folder / vname).resolve()
    return jp, vp, meta


def _purge_expired_trash(folder: Path) -> int:
    trash = folder / TRASH_DIR_NAME
    if not trash.exists():
        return 0
    now = time.time()
    count = 0
    for f in list(trash.iterdir()):
        if not f.is_file():
            continue
        try:
            age = now - f.stat().st_mtime
            if age > TRASH_TTL_SEC:
                f.unlink(missing_ok=True)
            elif f.suffix.lower() == ".mp4":
                count += 1
        except Exception:
            pass
    return count


def _move_to_trash(folder: Path, vp: Path, jp: Path) -> None:
    trash = folder / TRASH_DIR_NAME
    trash.mkdir(parents=True, exist_ok=True)
    for src in (vp, jp):
        if src.exists():
            dst = trash / src.name
            if dst.exists():
                dst = trash / f"{int(time.time())}_{src.name}"
            shutil.move(str(src), str(dst))
            try:
                os.utime(dst, None)
            except Exception:
                pass


def _norm_match_text(text: str) -> str:
    return re.sub(r"[^0-9a-zA-Z\u0E00-\u0E7F\u4e00-\u9fff]+", "", str(text or "").lower())


def _build_batch_lookup() -> Tuple[Dict[str, Dict[str, Any]], List[Tuple[str, Dict[str, Any]]]]:
    """Map exact output filename and normalized productTitle to Page 3 projects."""
    by_filename: Dict[str, Dict[str, Any]] = {}
    by_title: List[Tuple[str, Dict[str, Any]]] = []
    try:
        projects = batch_service.load_projects().get("projects") or []
    except Exception:
        projects = []
    for p in projects:
        if not isinstance(p, dict):
            continue
        out_path = str(p.get("outputPath") or "").strip()
        if out_path:
            by_filename[Path(out_path).name.lower()] = p
        nt = _norm_match_text(p.get("productTitle") or p.get("productName") or "")
        if len(nt) >= 8:
            by_title.append((nt, p))
    return by_filename, by_title


def _match_batch_project(
    video_name: str, by_filename: Dict[str, Dict[str, Any]], by_title: List[Tuple[str, Dict[str, Any]]]
) -> Optional[Dict[str, Any]]:
    bp = by_filename.get(video_name.lower())
    if bp:
        return bp
    stem = Path(video_name).stem
    stem_clean = re.sub(r"^\d+_", "", stem).strip()
    ns = _norm_match_text(stem_clean)
    if len(ns) < 8:
        return None
    for nt, p in by_title:
        if ns in nt or nt in ns or (len(ns) >= 14 and ns[:14] == nt[:14]):
            return p
    return None


def _enrich_meta_from_batch(meta: Dict[str, Any], bp: Optional[Dict[str, Any]]) -> bool:
    if not bp:
        return False
    changed = False
    url = str(bp.get("shopeeUrl") or "").strip()
    title = str(bp.get("productTitle") or bp.get("productName") or "").strip()
    desc = str(bp.get("productDesc") or "").strip()
    if url and not str(meta.get("shopeeUrl") or "").strip():
        meta["shopeeUrl"] = url
        changed = True
    if title and (not meta.get("productTitle") or re.match(r"^\d{2,3}_", str(meta.get("productTitle") or ""))):
        meta["productTitle"] = title
        changed = True
    if not meta.get("product") and (title or desc or url):
        meta["product"] = {
            "title": title or meta.get("productTitle") or "",
            "description": desc,
            "input_url": url or meta.get("shopeeUrl") or "",
        }
        changed = True
    return changed


def sync_library() -> Dict[str, Any]:
    folder = _output_dir()
    trash_count = _purge_expired_trash(folder)
    by_filename, by_prefix = _build_batch_lookup()
    mp4s = sorted(
        [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".mp4"],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    items: List[Dict[str, Any]] = []
    for vp in mp4s:
        jp = vp.with_suffix(".json")
        bp = _match_batch_project(vp.name, by_filename, by_prefix)
        if not jp.exists():
            now_ms = int(vp.stat().st_mtime * 1000)
            meta = {
                "videoFile": vp.name,
                "jsonFile": jp.name,
                "productTitle": vp.stem,
                "shopeeUrl": "",
                "product": None,
                "caption": "",
                "fbPageId": "",
                "status": "ready",
                "fbVideoId": "",
                "scheduledAt": None,
                "postedAt": None,
                "error": "",
                "createdAt": now_ms,
                "source": "batch" if bp else "imported",
            }
            _enrich_meta_from_batch(meta, bp)
            _write_meta(jp, meta)
        else:
            meta = _read_meta(jp) or {}
            meta["videoFile"] = vp.name
            meta["jsonFile"] = jp.name
            changed = _enrich_meta_from_batch(meta, bp)
            # If a previous server run crashed mid-post, reset "posting" to "failed"
            if meta.get("status") == "posting" and not _LIVE_STATUS.get("active"):
                meta["status"] = "failed"
                meta["error"] = meta.get("error") or "เซิร์ฟเวอร์รีสตาร์ทระหว่างโพสต์ — กดโพสต์ใหม่ได้"
                changed = True
            if changed:
                _write_meta(jp, meta)

        try:
            size_bytes = vp.stat().st_size
        except Exception:
            size_bytes = 0
        items.append({
            **meta,
            "fileSize": size_bytes,
            "videoUrl": f"/api/reels/video/{quote(vp.name)}",
        })

    cfg = load_reels_config()
    now_ms = int(time.time() * 1000)
    ext_connected = bool(_EXT_HELLO.get("lastSeen")) and (now_ms - int(_EXT_HELLO.get("lastSeen") or 0) < 20_000)
    return {
        "outputDir": str(folder),
        "trashCount": trash_count,
        "items": items,
        "posted": cfg.get("postedHistory", [])[-100:],
        "pages": _public_pages(cfg.get("fbPages", [])),
        "settings": {
            "fbIntervalMinutes": cfg["fbIntervalMinutes"],
            "fbAfterPost": cfg["fbAfterPost"],
            "autoAssignPages": cfg["autoAssignPages"],
            "aiLabel": cfg["aiLabel"],
            "captionPrompt": cfg["captionPrompt"],
        },
        "liveStatus": dict(_LIVE_STATUS),
        "extStatus": {
            "connected": ext_connected,
            "lastSeen": int(_EXT_HELLO.get("lastSeen") or 0),
            "version": str(_EXT_HELLO.get("version") or ""),
            "autoEnabled": bool(_EXT_HELLO.get("autoEnabled", True)),
            "queueLen": sum(1 for j in _EXT_QUEUE if j.get("status") in ("pending", "running")),
        },
    }


def register_rendered_video(
    saved_path: str,
    product_title: str = "",
    shopee_url: str = "",
    product: Optional[Dict[str, Any]] = None,
    caption: str = "",
    source: str = "studio",
) -> Optional[Dict[str, Any]]:
    vp = Path(saved_path)
    if not vp.exists():
        return None
    jp = vp.with_suffix(".json")
    now_ms = int(time.time() * 1000)
    meta = {
        "videoFile": vp.name,
        "jsonFile": jp.name,
        "productTitle": (product_title or vp.stem).strip(),
        "shopeeUrl": (shopee_url or "").strip(),
        "product": product,
        "caption": (caption or "").strip(),
        "fbPageId": "",
        "status": "ready",
        "fbVideoId": "",
        "scheduledAt": None,
        "postedAt": None,
        "error": "",
        "createdAt": now_ms,
        "source": source,
    }
    _write_meta(jp, meta)
    return meta


async def save_uploaded_video(
    filename: str,
    content: bytes,
    shopee_url: str = "",
    api_key: str = "",
    openrouter_api_key: str = "",
) -> Dict[str, Any]:
    folder = _output_dir()
    stem = _unique_stem(folder, filename or "uploaded_video")
    vp = folder / f"{stem}.mp4"
    jp = folder / f"{stem}.json"
    vp.write_bytes(content)

    product = None
    title = stem
    caption = ""
    clean_url = (shopee_url or "").strip()
    if clean_url:
        try:
            product = await shopee_service.fetch_shopee_product_info(clean_url)
            if product and product.get("title"):
                title = product["title"]
            cap_res = await generate_caption_via_api(
                product=product or {"title": title},
                url=clean_url,
                api_key=api_key,
                openrouter_api_key=openrouter_api_key,
            )
            caption = cap_res.get("caption", "")
        except Exception:
            caption = build_fallback_caption({"title": title}, clean_url)

    meta = {
        "videoFile": vp.name,
        "jsonFile": jp.name,
        "productTitle": title,
        "shopeeUrl": clean_url,
        "product": product,
        "caption": caption,
        "fbPageId": "",
        "status": "ready",
        "fbVideoId": "",
        "scheduledAt": None,
        "postedAt": None,
        "error": "",
        "createdAt": int(time.time() * 1000),
        "source": "uploaded",
    }
    _write_meta(jp, meta)
    return meta


def delete_reel(json_file: str) -> bool:
    jp, vp, _ = _resolve_clip_json(json_file)
    if vp.exists():
        vp.unlink(missing_ok=True)
    if jp.exists():
        jp.unlink(missing_ok=True)
    return True


# ---------------------------------------------------------------------------
# AI Caption Generation via API (Gemini / OpenRouter + Fallback)
# ---------------------------------------------------------------------------

def build_fallback_caption(product: Optional[Dict[str, Any]] = None, url: str = "") -> str:
    p = product or {}
    link = (url or p.get("input_url") or p.get("canonical_url") or "").strip()
    title = str(p.get("title") or "สินค้าแนะนำ").strip()
    price = float(p.get("price") or 0)
    orig = float(p.get("price_before_discount") or 0)
    rating = float(p.get("rating_star") or 0)
    rating_count = int(p.get("rating_count") or 0)
    sold = int(p.get("sold") or 0)
    highlights = (p.get("description_highlights") or [])[:3]

    lines: List[str] = []
    price_str = f" เริ่ม ฿{int(price):,}" if price > 0 else ""
    lines.append(f"🔥 {title}{price_str}")
    if link:
        lines.append(f"👉 สั่งเลย: {link}")
    for h in highlights:
        if str(h).strip():
            lines.append(f"✅ {str(h).strip()}")
    if rating > 0 or sold > 0:
        parts = []
        if rating > 0:
            parts.append(f"รีวิว ⭐ {rating:g}" + (f" จาก {rating_count:,} รีวิว" if rating_count > 0 else ""))
        if sold > 0:
            parts.append(f"ขายแล้ว {sold:,} ชิ้น")
        lines.append(f"✅ {' | '.join(parts)}")
    if price > 0:
        orig_text = f" (จาก ฿{int(orig):,})" if orig > price else ""
        lines.append(f"💰 ราคาลดพิเศษ ฿{int(price):,}{orig_text}")
    lines.append("🚚 พร้อมส่ง | 💵 เก็บเงินปลายทางได้")
    lines.append("#ของดีบอกต่อ #รีวิวสินค้า #ShopeeTH")
    return "\n".join(lines)


async def generate_caption_via_api(
    product: Optional[Dict[str, Any]] = None,
    url: str = "",
    prompt_template: str = "",
    api_key: str = "",
    openrouter_api_key: str = "",
) -> Dict[str, Any]:
    p = product or {}
    link = (url or p.get("input_url") or p.get("canonical_url") or "").strip()
    cfg = load_reels_config()
    caption_template = prompt_template or cfg.get("captionPrompt") or DEFAULT_CAPTION_PROMPT
    template_lines = caption_template.splitlines()
    example = caption_template.replace("{{URL}}", link).strip()

    or_keys = pick_rotated_openrouter_keys(openrouter_api_key)
    g_keys = pick_rotated_keys(api_key)
    if not or_keys and not g_keys:
        return {"caption": build_fallback_caption(p, link), "source": "fallback", "model": ""}

    product_facts = {
        "title": p.get("title") or "",
        "url": link,
        "price": float(p.get("price") or 0),
        "original_price": float(p.get("price_before_discount") or 0),
        "rating_star": float(p.get("rating_star") or 0),
        "rating_count": int(p.get("rating_count") or 0),
        "sold": int(p.get("sold") or 0),
        "shop_name": p.get("shop_name") or "",
        "highlights": (p.get("description_highlights") or [])[:6],
        "description": re.sub(r"\s+", " ", str(p.get("description") or "")).strip()[:800],
    }

    prompt = "\n".join([
        "สร้างแคปชั่นโพสต์ Facebook Reel ภาษาไทยสำหรับขายสินค้า Shopee โดยเลียนแบบโครงสร้าง การจัดวางบรรทัด อีโมจิ และน้ำเสียงจาก 'ตัวอย่างแคปชั่น' ด้านล่างนี้ให้ใกล้เคียงที่สุด",
        "กฎสำคัญ:",
        "- รักษาลำดับบรรทัดและตำแหน่งของแต่ละส่วนตามตัวอย่าง ห้ามสลับ ย้าย รวม หรือแยกบรรทัด",
        "- ให้หนึ่งบรรทัดในตัวอย่างเป็นหนึ่งบรรทัดในผลลัพธ์ โดยเปลี่ยนเฉพาะข้อความให้ตรงกับข้อมูลสินค้า; เว้นบรรทัดเฉพาะจุดที่ตัวอย่างเว้นไว้",
        "- ใช้เฉพาะข้อมูลจริงจาก 'ข้อมูลสินค้า' เท่านั้น ห้ามแต่งตัวเลข ราคา รีวิว ยอดขาย หรือสเปคที่ไม่มีในข้อมูลขึ้นมาเองเด็ดขาด",
        "- หากไม่มีข้อมูลราคา (price = 0), ราคาเดิม (original_price <= price), รีวิว (rating_star = 0) หรือยอดขาย (sold = 0) ให้ข้ามส่วน/บรรทัดนั้นไป",
        f"- ใช้ลิงก์สั่งซื้อเป็น {link} เท่านั้น (ห้ามใช้ลิงก์จากในตัวอย่าง)" if link else "- ไม่ต้องใส่ลิงก์สั่งซื้อหาก url เป็นค่าว่าง",
        "- ตอบกลับเฉพาะข้อความแคปชั่นสำเร็จรูปเท่านั้น ไม่ต้องมีคำอธิบายหรือเครื่องหมายคำพูดครอบ",
        "",
        "ตัวอย่างแคปชั่น:",
        example,
        "",
        "ข้อมูลสินค้า:",
        json.dumps(product_facts, ensure_ascii=False, indent=2),
    ])

    text = ""
    used_source = ""
    used_model = ""

    # 1. Try OpenRouter API
    if or_keys:
        async with httpx.AsyncClient(timeout=25.0) as client:
            for key in or_keys:
                for model in OPENROUTER_TEXT_MODELS:
                    try:
                        resp = await client.post(
                            "https://openrouter.ai/api/v1/chat/completions",
                            headers={
                                "Authorization": f"Bearer {key}",
                                "Content-Type": "application/json",
                                "HTTP-Referer": "http://localhost:8000",
                                "X-Title": "Douyin Bilibili Hub Reels",
                            },
                            json={
                                "model": model,
                                "messages": [{"role": "user", "content": prompt}],
                                "temperature": 0.7,
                                "max_tokens": 2048,
                            },
                        )
                        if resp.status_code != 200:
                            continue
                        data = resp.json()
                        raw = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                        if isinstance(raw, list):
                            raw = "".join(c.get("text", "") for c in raw if isinstance(c, dict))
                        cleaned = str(raw).strip()
                        if cleaned:
                            text = cleaned
                            used_source = "openrouter"
                            used_model = data.get("model") or model
                            break
                    except Exception:
                        continue
                if text:
                    break

    # 2. Fallback to Google Gemini API
    if not text and g_keys:
        async with httpx.AsyncClient(timeout=25.0) as client:
            for key in g_keys:
                for model in GEMINI_TEXT_MODELS:
                    try:
                        url_g = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model)}:generateContent"
                        resp = await client.post(
                            url_g,
                            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                            json={
                                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                                "generationConfig": {"temperature": 0.7, "maxOutputTokens": 4096},
                            },
                        )
                        if resp.status_code != 200:
                            continue
                        data = resp.json()
                        parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts") or []
                        cleaned = "".join(pt.get("text", "") for pt in parts if isinstance(pt, dict)).strip()
                        if cleaned:
                            text = cleaned
                            used_source = "gemini"
                            used_model = model
                            break
                    except Exception:
                        continue
                if text:
                    break

    if not text:
        return {"caption": build_fallback_caption(p, link), "source": "fallback", "model": ""}

    # Models sometimes omit the purchase URL. Insert it at the template's URL
    # line so the final caption keeps the same line order as the saved example.
    text = re.sub(r"^```(?:\w+)?\s*|\s*```$", "", text.strip())
    if link and link not in text:
        link_line = next(
            (i for i, line in enumerate(template_lines) if "{{URL}}" in line or re.search(r"https?://|สั่งเลย", line, re.I)),
            None,
        )
        caption_lines = text.splitlines()
        purchase_line = f"👉 สั่งเลย: {link}"
        insert_at = min(link_line if link_line is not None else len(caption_lines), len(caption_lines))
        caption_lines.insert(insert_at, purchase_line)
        text = "\n".join(caption_lines)
    return {"caption": text, "source": used_source, "model": used_model}


async def set_shopee_link_for_reel(
    json_file: str,
    shopee_url: str,
    api_key: str = "",
    openrouter_api_key: str = "",
) -> Dict[str, Any]:
    jp, _, meta = _resolve_clip_json(json_file)
    clean_url = (shopee_url or "").strip()
    if not clean_url:
        raise ValueError("กรุณาวางลิงก์สินค้า Shopee")
    product = await shopee_service.fetch_shopee_product_info(clean_url)
    meta["shopeeUrl"] = clean_url
    meta["product"] = product
    if product and product.get("title"):
        meta["productTitle"] = product["title"]
    cap_res = await generate_caption_via_api(
        product=product or {"title": meta.get("productTitle") or ""},
        url=clean_url,
        api_key=api_key,
        openrouter_api_key=openrouter_api_key,
    )
    meta["caption"] = cap_res["caption"]
    _write_meta(jp, meta)
    return meta


async def regen_caption_for_reel(
    json_file: str,
    api_key: str = "",
    openrouter_api_key: str = "",
) -> Dict[str, Any]:
    jp, vp, meta = _resolve_clip_json(json_file)
    if not str(meta.get("shopeeUrl") or "").strip():
        by_filename, by_prefix = _build_batch_lookup()
        bp = _match_batch_project(vp.name, by_filename, by_prefix)
        _enrich_meta_from_batch(meta, bp)
    product = meta.get("product") or {"title": meta.get("productTitle") or ""}
    url = meta.get("shopeeUrl") or ""
    cap_res = await generate_caption_via_api(
        product=product,
        url=url,
        api_key=api_key,
        openrouter_api_key=openrouter_api_key,
    )
    meta["caption"] = cap_res["caption"]
    _write_meta(jp, meta)
    return {**meta, "captionSource": cap_res.get("source"), "captionModel": cap_res.get("model")}


def update_caption_for_reel(json_file: str, caption: str) -> Dict[str, Any]:
    jp, _, meta = _resolve_clip_json(json_file)
    meta["caption"] = str(caption or "")
    _write_meta(jp, meta)
    return meta


# ---------------------------------------------------------------------------
# Page Balancing & Assignment (ported from VSO page-assign.js)
# ---------------------------------------------------------------------------

def _page_loads(items: List[Dict[str, Any]], pages: List[Dict[str, Any]]) -> Dict[str, int]:
    loads = {str(p["id"]): 0 for p in pages}
    for it in items:
        pid = str(it.get("fbPageId") or "")
        if pid in loads:
            loads[pid] += 1
    return loads


def _pick_least_loaded(pages: List[Dict[str, Any]], loads: Dict[str, int]) -> Optional[Dict[str, Any]]:
    if not pages:
        return None
    min_load = min(loads.get(str(p["id"]), 0) for p in pages)
    tied = [p for p in pages if loads.get(str(p["id"]), 0) == min_load]
    return random.choice(tied)


def assign_pages(json_files: List[str], mode: str = "single", page_id: str = "") -> int:
    cfg = load_reels_config()
    pages = _active_pages(cfg)
    folder = _output_dir()

    # Compute current loads across all clips in folder
    all_metas = []
    for jp in folder.glob("*.json"):
        m = _read_meta(jp)
        if m:
            all_metas.append(m)
    loads = _page_loads(all_metas, pages)

    updated = 0
    for jf in json_files:
        try:
            jp, _, meta = _resolve_clip_json(jf)
        except Exception:
            continue
        if meta.get("status") in ("posting", "waiting", "scheduled"):
            continue
        if mode == "balanced":
            if not str(meta.get("caption") or "").strip():
                continue
            target = _pick_least_loaded(pages, loads)
            if not target:
                continue
            pid = str(target["id"])
            loads[pid] = loads.get(pid, 0) + 1
            meta["fbPageId"] = pid
        else:
            pid = str(page_id or "").strip()
            if pid and not str(meta.get("caption") or "").strip():
                continue
            meta["fbPageId"] = pid
        meta["status"] = "ready"
        meta["error"] = ""
        _write_meta(jp, meta)
        updated += 1
    return updated


def auto_assign_library_clips() -> int:
    cfg = load_reels_config()
    pages = _active_pages(cfg)
    if not pages:
        return 0
    folder = _output_dir()
    all_metas = []
    eligible: List[str] = []
    for jp in folder.glob("*.json"):
        m = _read_meta(jp)
        if not m:
            continue
        all_metas.append(m)
        if (
            not m.get("fbPageId")
            and m.get("source") != "uploaded"
            and (m.get("status") or "ready") == "ready"
            and str(m.get("caption") or "").strip()
        ):
            eligible.append(jp.name)
    if not eligible:
        return 0
    return assign_pages(eligible, mode="balanced")


# ---------------------------------------------------------------------------
# Facebook Graph API v21.0 (ported from VSO facebook-reels.js)
# ---------------------------------------------------------------------------

async def test_page_connection(page_id: str, page_token: str) -> Dict[str, Any]:
    pid = str(page_id or "").strip()
    token = str(page_token or "").strip()
    if not pid or not token:
        raise ValueError("กรุณากรอก Page ID และ Page Access Token")

    base = f"https://graph.facebook.com/{GRAPH_VERSION}/{quote(pid)}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(base, params={"fields": "id,name,access_token", "access_token": token})
        data = resp.json() if resp.content else {}
        if resp.status_code != 200 or data.get("error"):
            resp = await client.get(base, params={"fields": "id,name", "access_token": token})
            data = resp.json() if resp.content else {}
        if resp.status_code != 200 or data.get("error"):
            msg = (data.get("error") or {}).get("message") or f"Facebook API HTTP {resp.status_code}"
            raise ValueError(msg)

        page_only_token = str(data.get("access_token") or "").strip() or token
        me_resp = await client.get(
            f"https://graph.facebook.com/{GRAPH_VERSION}/me",
            params={"fields": "id,name", "access_token": page_only_token},
        )
        me_data = me_resp.json() if me_resp.content else {}
        if me_resp.status_code == 200 and me_data.get("id") and me_data["id"] != data.get("id"):
            raise ValueError(
                f'Token นี้เป็นของ "{me_data.get("name") or me_data["id"]}" ({me_data["id"]}) '
                f'ไม่ตรงกับเพจ "{data.get("name") or pid}" ({pid}) — ต้องใช้ Page Access Token ของเพจนี้โดยตรง หรือใช้ User Token'
            )

        return {
            "id": str(data.get("id") or pid),
            "name": str(data.get("name") or pid),
            "pageToken": page_only_token,
            "exchanged": page_only_token != token,
        }


async def add_or_update_page(page_id: str = "", page_token: str = "", page_name: str = "") -> Dict[str, Any]:
    name = str(page_name or "").strip() or str(page_id or "").strip()
    pid = str(page_id or "").strip()
    if not name and not pid:
        raise ValueError("กรุณากรอกชื่อเพจ / โฟลเดอร์")
    if not pid:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()[:24]
        pid = f"page_{slug}_{int(time.time()) % 100000}" if slug else f"page_{int(time.time() * 1000)}"

    cfg = load_reels_config()
    pages = cfg.get("fbPages", [])
    entry = {
        "id": pid,
        "name": name or pid,
        "token": "",
        "tokenUpdatedAt": 0,
        "disabled": False,
    }
    idx = next((i for i, p in enumerate(pages) if str(p.get("id")) == pid), -1)
    if idx >= 0:
        entry["disabled"] = bool(pages[idx].get("disabled", False))
        pages[idx] = entry
    else:
        pages.append(entry)
    cfg["fbPages"] = pages
    save_reels_config(cfg)
    return {
        "page": _public_pages([entry])[0],
        "exchanged": False,
        "pages": _public_pages(pages),
    }


def toggle_page(page_id: str, disabled: bool) -> List[Dict[str, Any]]:
    cfg = load_reels_config()
    pid = str(page_id or "").strip()
    for p in cfg.get("fbPages", []):
        if str(p.get("id")) == pid:
            p["disabled"] = bool(disabled)
            break
    save_reels_config(cfg)
    return _public_pages(cfg["fbPages"])


def delete_page(page_id: str) -> List[Dict[str, Any]]:
    cfg = load_reels_config()
    pid = str(page_id or "").strip()
    cfg["fbPages"] = [p for p in cfg.get("fbPages", []) if str(p.get("id")) != pid]
    save_reels_config(cfg)
    return _public_pages(cfg["fbPages"])


async def publish_reel_to_facebook(
    page_id: str,
    page_token: str,
    video_path: Path,
    caption: str,
    scheduled_unix_sec: Optional[int] = None,
) -> Dict[str, Any]:
    pid = str(page_id or "").strip()
    token = str(page_token or "").strip()
    if not pid or not token:
        raise RuntimeError("ยังไม่ได้ตั้งค่า Facebook Page ID หรือ Page Access Token")
    if not video_path.exists() or video_path.stat().st_size == 0:
        raise RuntimeError("ไม่พบไฟล์วิดีโอสำหรับอัปโหลด")

    video_bytes = video_path.read_bytes()
    file_size = len(video_bytes)

    async with httpx.AsyncClient(timeout=180.0) as client:
        # 1. Start upload session
        start_resp = await client.post(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{quote(pid)}/video_reels",
            data={"upload_phase": "start", "access_token": token},
        )
        start_data = start_resp.json() if start_resp.content else {}
        if start_resp.status_code != 200 or start_data.get("error") or not start_data.get("video_id") or not start_data.get("upload_url"):
            msg = (start_data.get("error") or {}).get("message") or f"เริ่มอัปโหลด Reel ไม่สำเร็จ (HTTP {start_resp.status_code})"
            raise RuntimeError(msg)

        video_id = str(start_data["video_id"])
        upload_url = str(start_data["upload_url"])

        # 2. Binary upload to rupload.facebook.com
        up_resp = await client.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {token}",
                "offset": "0",
                "file_size": str(file_size),
            },
            content=video_bytes,
        )
        up_data = up_resp.json() if up_resp.content else {}
        if up_resp.status_code != 200 or up_data.get("error") or up_data.get("success") is False:
            msg = (up_data.get("error") or {}).get("message") or f"อัปโหลดไฟล์วิดีโอไม่สำเร็จ (HTTP {up_resp.status_code})"
            raise RuntimeError(msg)

        # 3. Finish & publish (or schedule on Meta servers)
        finish_data_form: Dict[str, str] = {
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "SCHEDULED" if scheduled_unix_sec else "PUBLISHED",
            "description": str(caption or ""),
            "access_token": token,
        }
        if scheduled_unix_sec:
            finish_data_form["scheduled_publish_time"] = str(int(scheduled_unix_sec))

        fin_resp = await client.post(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{quote(pid)}/video_reels",
            data=finish_data_form,
        )
        fin_data = fin_resp.json() if fin_resp.content else {}
        if fin_resp.status_code != 200 or fin_data.get("error") or fin_data.get("success") is False:
            msg = (fin_data.get("error") or {}).get("message") or f"เผยแพร่ Reel ไม่สำเร็จ (HTTP {fin_resp.status_code})"
            raise RuntimeError(msg)

    return {
        "videoId": video_id,
        "scheduledAt": int(scheduled_unix_sec * 1000) if scheduled_unix_sec else None,
    }


# ---------------------------------------------------------------------------
# Background Publish & Schedule Runner
# ---------------------------------------------------------------------------

def _update_live(active: bool, message: str, total: int = 0, done: int = 0, failed: int = 0) -> None:
    _LIVE_STATUS.update({
        "active": active,
        "message": message,
        "total": total,
        "done": done,
        "failed": failed,
        "updatedAt": int(time.time() * 1000),
    })


async def _run_publish_jobs(jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cfg = load_reels_config()
    after_post = cfg.get("fbAfterPost", "trash")
    folder = _output_dir()
    total = len(jobs)
    done_cnt = 0
    fail_cnt = 0
    _update_live(True, f"กำลังโพสต์วิดีโอ 0/{total} คลิป...", total, 0, 0)

    # Group by page so different pages run concurrently while same page respects spacing
    by_page: Dict[str, List[Dict[str, Any]]] = {}
    for j in jobs:
        by_page.setdefault(j["pageId"], []).append(j)

    results: List[Dict[str, Any]] = []

    async def _run_page_group(pid: str, pjobs: List[Dict[str, Any]]) -> None:
        nonlocal done_cnt, fail_cnt
        page = _find_page(pid, cfg)
        for idx, j in enumerate(pjobs):
            jf = j["jsonFile"]
            wait_sec = j.get("delaySec", 0)
            if wait_sec > 0:
                _update_live(True, f"รอคิวโพสต์ {page.get('name', pid) if page else pid} ({done_cnt}/{total})...", total, done_cnt, fail_cnt)
                await asyncio.sleep(wait_sec)
            try:
                jp, vp, meta = _resolve_clip_json(jf)
                if meta.get("status") != "waiting":
                    continue
                if not page or not page.get("token"):
                    raise RuntimeError("ไม่พบเพจหรือ Page Access Token")
                if not str(meta.get("caption") or "").strip():
                    raise RuntimeError("คลิปนี้ยังไม่มีแคปชั่น")

                meta["status"] = "posting"
                meta["error"] = ""
                _write_meta(jp, meta)

                sched_unix = j.get("scheduledUnixSec")
                res = await publish_reel_to_facebook(
                    page_id=page["id"],
                    page_token=page["token"],
                    video_path=vp,
                    caption=meta["caption"],
                    scheduled_unix_sec=sched_unix,
                )

                now_ms = int(time.time() * 1000)
                if sched_unix:
                    meta["status"] = "scheduled"
                    meta["fbVideoId"] = res["videoId"]
                    meta["scheduledAt"] = res["scheduledAt"]
                    meta["error"] = ""
                    _write_meta(jp, meta)
                else:
                    meta["status"] = "posted"
                    meta["fbVideoId"] = res["videoId"]
                    meta["postedAt"] = now_ms
                    meta["error"] = ""
                    _write_meta(jp, meta)

                    c2 = load_reels_config()
                    hist = c2.get("postedHistory", [])
                    hist.append({
                        "videoFile": meta["videoFile"],
                        "productTitle": meta.get("productTitle") or meta["videoFile"],
                        "fbPageId": page["id"],
                        "fbPageName": page.get("name") or page["id"],
                        "fbVideoId": res["videoId"],
                        "postedAt": now_ms,
                    })
                    c2["postedHistory"] = hist[-200:]
                    save_reels_config(c2)

                    if after_post == "delete":
                        vp.unlink(missing_ok=True)
                        jp.unlink(missing_ok=True)
                    else:
                        _move_to_trash(folder, vp, jp)

                done_cnt += 1
                results.append({"jsonFile": jf, "ok": True, "videoId": res["videoId"]})
            except Exception as exc:
                fail_cnt += 1
                try:
                    jp, _, meta = _resolve_clip_json(jf)
                    meta["status"] = "failed"
                    meta["error"] = str(exc)
                    _write_meta(jp, meta)
                except Exception:
                    pass
                results.append({"jsonFile": jf, "ok": False, "error": str(exc)})
            _update_live(True, f"โพสต์วิดีโอ {done_cnt + fail_cnt}/{total} คลิป (สำเร็จ {done_cnt}, ล้มเหลว {fail_cnt})", total, done_cnt, fail_cnt)

    await asyncio.gather(*[_run_page_group(pid, pjobs) for pid, pjobs in by_page.items()])
    _update_live(False, f"เสร็จสิ้น: สำเร็จ {done_cnt} คลิป" + (f", ล้มเหลว {fail_cnt} คลิป" if fail_cnt else ""), total, done_cnt, fail_cnt)
    return results


def start_publish_reels(
    json_files: List[str],
    mode: str = "now",
    start_at_ms: Optional[int] = None,
    interval_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    cfg = load_reels_config()
    gap_min = max(1, min(1440, int(interval_minutes or cfg["fbIntervalMinutes"] or 15)))
    now_ms = int(time.time() * 1000)

    if mode == "schedule":
        if not start_at_ms or start_at_ms < now_ms + 11 * 60 * 1000:
            raise ValueError("การตั้งเวลาโพสต์ต้องห่างจากเวลาปัจจุบันอย่างน้อย 11 นาที (ข้อกำหนดของ Facebook)")

    # Build jobs per page preserving order
    page_counters: Dict[str, int] = {}
    jobs: List[Dict[str, Any]] = []
    for jf in json_files:
        jp, _, meta = _resolve_clip_json(jf)
        pid = str(meta.get("fbPageId") or "").strip()
        if not pid:
            continue
        idx = page_counters.get(pid, 0)
        page_counters[pid] = idx + 1
        if mode == "schedule":
            sched_unix = int((start_at_ms + idx * gap_min * 60 * 1000) // 1000)
            meta["status"] = "waiting"
            meta["scheduledAt"] = sched_unix * 1000
            _write_meta(jp, meta)
            jobs.append({"jsonFile": jp.name, "pageId": pid, "scheduledUnixSec": sched_unix, "delaySec": 0})
        else:
            # First clip of each page posts immediately.
            # If interval >= 11 min, schedule subsequent clips on Meta servers immediately so they don't wait in RAM.
            # Otherwise stagger in background.
            if idx == 0:
                meta["status"] = "waiting"
                _write_meta(jp, meta)
                jobs.append({"jsonFile": jp.name, "pageId": pid, "scheduledUnixSec": None, "delaySec": 0})
            elif idx * gap_min >= 11:
                sched_unix = int((now_ms + idx * gap_min * 60 * 1000) // 1000)
                meta["status"] = "waiting"
                meta["scheduledAt"] = sched_unix * 1000
                _write_meta(jp, meta)
                jobs.append({"jsonFile": jp.name, "pageId": pid, "scheduledUnixSec": sched_unix, "delaySec": 0})
            else:
                meta["status"] = "waiting"
                _write_meta(jp, meta)
                jobs.append({"jsonFile": jp.name, "pageId": pid, "scheduledUnixSec": None, "delaySec": gap_min * 60})

    if not jobs:
        raise ValueError("ไม่พบคลิปที่พร้อมโพสต์ (ต้องส่งเข้าเพจและมีแคปชั่นก่อน)")

    task = asyncio.create_task(_run_publish_jobs(jobs))
    _ACTIVE_TASKS.add(task)
    task.add_done_callback(_ACTIVE_TASKS.discard)
    return {"queued": len(jobs), "mode": mode}


def start_publish_pages(
    page_ids: List[str],
    per_page: int = 3,
    mode: str = "now",
    start_at_ms: Optional[int] = None,
    interval_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    n = max(1, min(10, int(per_page or 1)))
    folder = _output_dir()
    all_metas: List[Dict[str, Any]] = []
    for jp in folder.glob("*.json"):
        m = _read_meta(jp)
        if m:
            all_metas.append(m)

    picked: List[str] = []
    for pid in page_ids:
        ready = [
            m for m in all_metas
            if str(m.get("fbPageId") or "") == str(pid)
            and (m.get("status") or "ready") == "ready"
            and str(m.get("caption") or "").strip()
        ]
        ready.sort(key=lambda m: m.get("createdAt") or 0)
        picked.extend([m["jsonFile"] for m in ready[:n]])

    return start_publish_reels(
        json_files=picked,
        mode=mode,
        start_at_ms=start_at_ms,
        interval_minutes=interval_minutes,
    )


async def cancel_scheduled_reels(json_files: List[str]) -> Dict[str, Any]:
    cfg = load_reels_config()
    cancelled = 0
    errors: List[str] = []
    async with httpx.AsyncClient(timeout=20.0) as client:
        for jf in json_files:
            try:
                jp, _, meta = _resolve_clip_json(jf)
            except Exception as exc:
                errors.append(str(exc))
                continue
            status = meta.get("status") or "ready"
            if status not in ("waiting", "scheduled"):
                continue

            fb_video_id = str(meta.get("fbVideoId") or "").strip()
            pid = str(meta.get("fbPageId") or "").strip()
            if status == "scheduled" and fb_video_id and pid:
                page = _find_page(pid, cfg)
                token = str((page or {}).get("token") or "").strip()
                if token:
                    try:
                        resp = await client.delete(
                            f"https://graph.facebook.com/{GRAPH_VERSION}/{quote(fb_video_id)}",
                            params={"access_token": token},
                        )
                        data = resp.json() if resp.content else {}
                        err_obj = data.get("error") or {}
                        # code 100 / 803 means already deleted on Meta side -> still reset locally
                        if resp.status_code != 200 and err_obj and err_obj.get("code") not in (100, 803):
                            errors.append(f"{meta.get('videoFile')}: {err_obj.get('message') or f'HTTP {resp.status_code}'}")
                    except Exception as exc:
                        errors.append(f"{meta.get('videoFile')}: {exc}")

            meta["status"] = "ready"
            meta["fbVideoId"] = ""
            meta["scheduledAt"] = None
            meta["error"] = ""
            _write_meta(jp, meta)
            _EXT_QUEUE[:] = [j for j in _EXT_QUEUE if j.get("jsonFile") != jp.name]
            cancelled += 1

    return {"cancelled": cancelled, "errors": errors}


# ---------------------------------------------------------------------------
# Chrome Extension Automate Post Bridge (/ext/fb/*)
# ---------------------------------------------------------------------------

_EXT_QUEUE: List[Dict[str, Any]] = []
_EXT_HELLO: Dict[str, Any] = {"lastSeen": 0, "version": "", "autoEnabled": True}


def ext_hello(payload: Dict[str, Any]) -> Dict[str, Any]:
    _EXT_HELLO.update({
        "lastSeen": int(time.time() * 1000),
        "version": str(payload.get("version") or ""),
        "autoEnabled": bool(payload.get("autoEnabled", True)),
    })
    return {
        "ok": True,
        "queueLen": sum(1 for j in _EXT_QUEUE if j.get("status") in ("pending", "running")),
    }


def ext_get_queue() -> Dict[str, Any]:
    _EXT_HELLO["lastSeen"] = int(time.time() * 1000)
    cfg = load_reels_config()
    folder = _output_dir()
    library_clips: List[Dict[str, Any]] = []
    page_clips: List[Dict[str, Any]] = []
    for jp in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        m = _read_meta(jp)
        if not m:
            continue
        st = m.get("status") or "ready"
        if st not in ("ready", "failed"):
            continue
        pid = str(m.get("fbPageId") or "").strip()
        pg = _find_page(pid, cfg) if pid else None
        row = {
            "jsonFile": jp.name,
            "videoFile": m.get("videoFile") or (jp.stem + ".mp4"),
            "productTitle": m.get("productTitle") or jp.stem,
            "pageId": pid,
            "pageName": (pg or {}).get("name") or pid,
            "caption": m.get("caption") or "",
            "status": st,
        }
        if pid:
            page_clips.append(row)
        else:
            library_clips.append(row)
    return {
        "ok": True,
        "autoEnabled": bool(_EXT_HELLO.get("autoEnabled", True)),
        "aiLabel": bool(cfg.get("aiLabel", False)),
        "queue": [dict(j) for j in _EXT_QUEUE],
        "libraryClips": library_clips[:60],
        "pageClips": page_clips[:60],
        "readyClips": page_clips[:60],
        "pages": _public_pages(_active_pages(cfg)),
        "liveStatus": dict(_LIVE_STATUS),
    }


def ext_run_now(job_id: str) -> Dict[str, Any]:
    now_ms = int(time.time() * 1000)
    for j in _EXT_QUEUE:
        if j.get("jobId") == job_id and j.get("status") == "pending":
            j["runAtMs"] = now_ms
            j["mode"] = "now"
            return {"ok": True}
    return {"ok": False, "error": "ไม่พบงานที่รอคิว"}


def ext_cancel_job(job_id: str) -> Dict[str, Any]:
    job = next((j for j in _EXT_QUEUE if j.get("jobId") == job_id), None)
    if not job:
        return {"ok": False, "error": "ไม่พบงาน"}
    _EXT_QUEUE[:] = [j for j in _EXT_QUEUE if j.get("jobId") != job_id]
    try:
        jp, _, meta = _resolve_clip_json(job["jsonFile"])
        if meta.get("status") in ("waiting", "posting"):
            meta["status"] = "ready"
            meta["scheduledAt"] = None
            meta["error"] = ""
            _write_meta(jp, meta)
    except Exception:
        pass
    return {"ok": True}


def ext_poll() -> Optional[Dict[str, Any]]:
    _EXT_HELLO["lastSeen"] = int(time.time() * 1000)
    if not _EXT_HELLO.get("autoEnabled", True):
        return None
    # Only one running extension job at a time so tabs don't collide
    if any(j.get("status") == "running" for j in _EXT_QUEUE):
        return None
    now_ms = int(time.time() * 1000)
    for j in _EXT_QUEUE:
        if j.get("status") == "pending" and int(j.get("runAtMs") or 0) <= now_ms:
            j["status"] = "running"
            j["startedAtMs"] = now_ms
            try:
                jp, _, meta = _resolve_clip_json(j["jsonFile"])
                meta["status"] = "posting"
                meta["error"] = ""
                _write_meta(jp, meta)
            except Exception:
                pass
            _update_live(True, f"🧩 Extension กำลังโพสต์: {j.get('videoFile')}", len(_EXT_QUEUE), 0, 0)
            return dict(j)
    return None


def ext_result(job_id: str, ok: bool, error: str = "", post_url: str = "") -> Dict[str, Any]:
    job = next((j for j in _EXT_QUEUE if j.get("jobId") == job_id), None)
    if not job:
        return {"ok": False, "error": "ไม่พบงาน"}

    _EXT_QUEUE[:] = [j for j in _EXT_QUEUE if j.get("jobId") != job_id]
    jf = job["jsonFile"]
    cfg = load_reels_config()
    after_post = cfg.get("fbAfterPost", "trash")
    folder = _output_dir()
    now_ms = int(time.time() * 1000)

    try:
        jp, vp, meta = _resolve_clip_json(jf)
        if ok:
            if job.get("mode") == "schedule" and job.get("scheduledAtMs"):
                meta["status"] = "scheduled"
                meta["scheduledAt"] = job["scheduledAtMs"]
                meta["error"] = ""
                _write_meta(jp, meta)
            else:
                meta["status"] = "posted"
                meta["postedAt"] = now_ms
                meta["error"] = ""
                _write_meta(jp, meta)

                hist = cfg.get("postedHistory", [])
                hist.append({
                    "videoFile": meta["videoFile"],
                    "productTitle": meta.get("productTitle") or meta["videoFile"],
                    "fbPageId": job["pageId"],
                    "fbPageName": job.get("pageName") or job["pageId"],
                    "fbVideoId": post_url or "extension",
                    "postedAt": now_ms,
                })
                cfg["postedHistory"] = hist[-200:]
                save_reels_config(cfg)

                if after_post == "delete":
                    vp.unlink(missing_ok=True)
                    jp.unlink(missing_ok=True)
                else:
                    _move_to_trash(folder, vp, jp)
        else:
            meta["status"] = "failed"
            meta["error"] = str(error or "Extension โพสต์ไม่สำเร็จ")
            _write_meta(jp, meta)
    except Exception:
        pass

    remaining = sum(1 for j in _EXT_QUEUE if j.get("status") in ("pending", "running"))
    _update_live(
        remaining > 0,
        f"🧩 Extension: เหลืออีก {remaining} คลิป" if remaining else ("🧩 Extension โพสต์สำเร็จ" if ok else f"🧩 Extension ผิดพลาด: {error}"),
        remaining,
        1 if ok else 0,
        0 if ok else 1,
    )
    return {"ok": True}


def enqueue_extension_posts(
    json_files: List[str],
    mode: str = "now",
    start_at_ms: Optional[int] = None,
    interval_minutes: Optional[int] = None,
    target_page_id: str = "",
    ai_label: Optional[bool] = None,
) -> Dict[str, Any]:
    cfg = load_reels_config()
    raw_gap = interval_minutes if interval_minutes is not None else cfg.get("fbIntervalMinutes", 0)
    gap_min = max(0, min(1440, int(raw_gap)))
    use_ai_label = bool(cfg.get("aiLabel", False)) if ai_label is None else bool(ai_label)
    now_ms = int(time.time() * 1000)

    if mode == "schedule":
        if not start_at_ms or start_at_ms < now_ms + 11 * 60 * 1000:
            raise ValueError("การตั้งเวลาโพสต์ต้องห่างจากเวลาปัจจุบันอย่างน้อย 11 นาที")

    page_counters: Dict[str, int] = {}
    queued = 0
    for jf in json_files:
        jp, vp, meta = _resolve_clip_json(jf)
        if not vp.exists():
            continue
        pid = str(meta.get("fbPageId") or "").strip() or str(target_page_id or "").strip()
        page = _find_page(pid, cfg) if pid else None
        key = pid or "__current_open_page__"
        idx = page_counters.get(key, 0)
        page_counters[key] = idx + 1

        cap = str(meta.get("caption") or "").strip() or str(meta.get("productTitle") or "").strip()

        if mode == "schedule":
            sched_ms = int(start_at_ms + idx * gap_min * 60 * 1000)
            run_at_ms = now_ms
        else:
            sched_ms = None
            run_at_ms = now_ms + idx * gap_min * 60 * 1000

        job_id = f"ext_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
        meta["status"] = "waiting"
        meta["scheduledAt"] = sched_ms or (run_at_ms if (idx > 0 and gap_min > 0) else None)
        meta["error"] = ""
        _write_meta(jp, meta)

        _EXT_QUEUE[:] = [j for j in _EXT_QUEUE if j.get("jsonFile") != jp.name]
        _EXT_QUEUE.append({
            "jobId": job_id,
            "jsonFile": jp.name,
            "videoFile": vp.name,
            "videoUrl": f"/api/reels/video/{quote(vp.name)}",
            "pageId": pid,
            "pageName": (page or {}).get("name") or (pid or "เพจที่เปิดอยู่"),
            "caption": cap,
            "aiLabel": use_ai_label,
            "mode": mode,
            "scheduledAtMs": sched_ms,
            "runAtMs": run_at_ms,
            "status": "pending",
        })
        queued += 1

    if queued == 0:
        raise ValueError("ไม่พบคลิปที่พร้อมส่งให้ Extension")

    _update_live(True, f"🧩 ส่งคิวให้ Extension แล้ว {queued} คลิป (รอ Extension ดึงงาน)", queued, 0, 0)
    return {"queued": queued, "mode": mode}

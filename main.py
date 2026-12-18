from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from starlette.background import BackgroundTask
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from services.bilibili_service import BilibiliService
from services.douyin_service import DouyinService
from services.shopee_service import (
    add_channel,
    build_chinese_search_keywords,
    fetch_shopee_product_info,
    get_shopee_cookie,
    list_channels,
    prepare_chinese_keywords,
    refresh_all_channels,
    refresh_channel,
    remove_channel,
    set_shopee_cookie,
    translate_thai_to_chinese,
    translate_to_chinese,
    update_channel_label,
)
from services.net_guard import guarded_client
from services import batch_service
from services import reels_post_service
from services import cache_service
from services import frame_render_service
from services import xhs_service
from services.xhs_browser import xhs_browser
from services.downloader import (
    USER_AGENT,
    download_with_ytdlp,
    get_referer_for_url,
    sanitize_filename,
)
from services.video_studio_service import (
    CLIP_CACHE_DIR,
    VOICE_CATALOG,
    convert_video_data_url_to_mp4,
    convert_video_file_to_mp4,
    generate_product_review_script,
    load_studio_config,
    save_studio_config,
    smart_split_scenes,
    synthesize_voiceover_and_timings,
    test_gemini_api_key,
)

app = FastAPI(
    title="Douyin & Bilibili Video Search & Downloader Hub",
    version="1.0.0",
)

# This app holds API keys and login cookies, so it only answers its own page on this machine.
# No CORS: other websites must not be able to read /api responses or drive the API.
# Extra hostnames (e.g. a LAN IP when running with --host 0.0.0.0) can be allowed with
# HUB_ALLOWED_HOSTS="192.168.1.20,mypc.local".
_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"} | {
    h.strip().lower() for h in os.environ.get("HUB_ALLOWED_HOSTS", "").split(",") if h.strip()
}


def _hostname(netloc: str) -> str:
    netloc = (netloc or "").strip().lower()
    if netloc.startswith("["):
        return netloc.split("]", 1)[0] + "]"
    return netloc.rsplit(":", 1)[0] if netloc.count(":") == 1 else netloc


@app.middleware("http")
async def same_origin_guard(request: Request, call_next):
    # Host check blocks DNS-rebinding (evil.com resolving to 127.0.0.1)
    host = request.headers.get("host", "")
    if _hostname(host) not in _ALLOWED_HOSTS:
        return JSONResponse(status_code=403, content={"detail": "Forbidden host"})
    # Origin check blocks cross-site fetch/form posts from other websites
    # Exception: /ext/fb/* routes are called by our local Chrome Extension
    origin = request.headers.get("origin")
    if request.url.path.startswith("/ext/fb/"):
        if origin and not re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
            return JSONResponse(status_code=403, content={"detail": "Cross-origin request blocked"})
        return await call_next(request)
    if origin and origin != "null":
        origin_netloc = origin.split("://", 1)[-1].rstrip("/")
        if origin_netloc.lower() != host.lower():
            return JSONResponse(status_code=403, content={"detail": "Cross-origin request blocked"})
    elif request.url.path.startswith("/api/") and (
        origin == "null" or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        # e.g. <img src="http://localhost:8000/api/..."> embedded in another website
        return JSONResponse(status_code=403, content={"detail": "Cross-origin request blocked"})
    return await call_next(request)


@app.middleware("http")
async def disable_static_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in ("/", "/index.html", "/app.js", "/studio.js", "/batch.js", "/reels.js", "/styles.css"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response

bilibili_service = BilibiliService()
douyin_service = DouyinService()

from services.paths import STATIC_DIR


class ResolveRequest(BaseModel):
    url: str


class ShopeeAnalyzeRequest(BaseModel):
    url: str
    custom_keyword: str = ""
    platform: str = "all"
    limit: int = 75
    skip_search: bool = False
    use_ai_keywords: Optional[bool] = None
    api_key: str = ""
    openrouter_api_key: str = ""


class AiKeywordsRequest(BaseModel):
    title: str
    description: str = ""
    categories: List[str] = []
    attributes: List[str] = []
    api_key: str = ""
    openrouter_api_key: str = ""


class SettingsRequest(BaseModel):
    douyin_cookie: str = ""
    shopee_cookie: str = ""


class AddChannelRequest(BaseModel):
    cookie: str
    label: str = ""


class UpdateChannelLabelRequest(BaseModel):
    label: str


@app.on_event("startup")
async def startup_event():
    # Pre-warm guest cookies in background so first Douyin download/preview is instant
    asyncio.create_task(douyin_service.ensure_signing_cookies())
    asyncio.create_task(_cache_cleanup_loop())


async def _cache_cleanup_loop():
    """Clean the clip cache + temp downloads at startup, then every 6 hours."""
    await asyncio.sleep(5)
    while True:
        try:
            await asyncio.to_thread(cache_service.run_cleanup)
        except Exception as exc:  # never let cleanup take the server down
            print(f"[cache] cleanup failed: {exc}")
        await asyncio.sleep(cache_service.INTERVAL_SECONDS)


@app.on_event("shutdown")
async def shutdown_event():
    xhs_browser.shutdown()


MAX_KEYWORD_GROUPS = 3
ALL_PLATFORMS = ("douyin", "bilibili", "xhs")


def _split_keyword_groups(keyword: str) -> List[str]:
    """'A | B | C' or 'A, B, C' -> ['A', 'B', 'C'] (max 3). Drops junk groups like '100%' that have no letters."""
    groups: List[str] = []
    for g in re.split(r"[,，|｜]+", keyword or ""):
        g = g.strip()
        if g and re.search(r"[A-Za-z一-鿿฀-๿]", g) and g not in groups:
            groups.append(g)
    return groups[:MAX_KEYWORD_GROUPS] or [(keyword or "").strip()]


def _interleave_unique(lists: List[List[Dict[str, Any]]], limit: int) -> List[Dict[str, Any]]:
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for idx in range(max((len(lst) for lst in lists), default=0)):
        for lst in lists:
            if idx < len(lst):
                item = lst[idx]
                key = (item.get("platform"), item.get("id"))
                if key not in seen:
                    seen.add(key)
                    out.append(item)
                    if len(out) >= limit:
                        return out
    return out


@app.get("/api/prepare-search")
async def prepare_search_endpoint(
    q: str = Query(..., min_length=1, description="Raw single or multi-keyword query"),
):
    raw_query = q.strip()
    zh_keywords = await prepare_chinese_keywords(raw_query, max_keywords=3)
    return {
        "query": raw_query,
        "zh_keywords": zh_keywords,
        "has_xhs_cookie": bool(xhs_service.get_xhs_cookie()),
    }


@app.get("/api/search")
async def search_videos(
    q: str = Query(..., min_length=1, description="Keyword to search (Thai, English, or Chinese)"),
    platform: str = Query("all", description="all, or a comma list of: douyin, bilibili, xhs"),
    page: int = Query(1, ge=1),
    limit: int = Query(75, ge=4, le=150),
    single: bool = Query(False, description="True when called for one Chinese keyword at a time"),
    xhs_mode: str = Query("default", description="default or har"),
):
    raw_query = q.strip()
    platform_norm = platform.lower().strip()
    # "all" = every platform (RedNote only when a cookie is saved); otherwise only the ones listed
    chosen = {p.strip() for p in platform_norm.split(",") if p.strip()} & {"all", *ALL_PLATFORMS}
    if not chosen:
        chosen = {"all"}

    # Always ensure keywords are translated into Chinese (even if mixed Thai/English/Chinese)
    if single:
        if re.search(r"[\u4e00-\u9fff]", raw_query) and not re.search(r"[\u0e00-\u0e7f]", raw_query):
            groups = [raw_query]
            search_keyword = raw_query
        else:
            zh_list = await prepare_chinese_keywords(raw_query, max_keywords=1)
            groups = [zh_list[0]] if zh_list else [raw_query]
            search_keyword = groups[0]
    else:
        zh_list = await prepare_chinese_keywords(raw_query, max_keywords=3)
        groups = zh_list if zh_list else _split_keyword_groups(raw_query)
        search_keyword = " | ".join(groups)

    xhs_notice = ""

    async def _platform_search(search_fn, enabled: bool) -> List[Dict[str, Any]]:
        nonlocal xhs_notice
        if not enabled:
            return []
        # Search each Chinese keyword sequentially with full quota so platforms never rate-limit or drop results!
        lists: List[List[Dict[str, Any]]] = []
        for g in groups:
            try:
                r = await search_fn(g, page=page, limit=limit)
                if isinstance(r, list) and r:
                    lists.append(r)
            except xhs_service.XhsError as err:
                xhs_notice = str(err)
            except Exception:
                continue
        return _interleave_unique(lists, limit)

    # RedNote search needs the user's login cookie; without one, skip it quietly in "all" mode
    want_xhs = "xhs" in chosen or ("all" in chosen and bool(xhs_service.get_xhs_cookie()))
    xhs_limit = min(limit, 30) if "all" in chosen else min(limit, 60)

    async def _safe_xhs_search() -> List[Dict[str, Any]]:
        nonlocal xhs_notice
        if not want_xhs:
            return []
        # RedNote searches keyword 1 first. If video(s) are found, return immediately!
        # Only if keyword 1 returns no videos (0 results), fall back to keyword 2, then keyword 3 in order.
        for g in groups:
            kw = g.strip()
            if not kw:
                continue
            try:
                res = await asyncio.wait_for(
                    xhs_service.search_notes(kw, page=page, limit=xhs_limit, mode=xhs_mode),
                    timeout=40.0,
                )
                if res and len(res) > 0:
                    return res
            except xhs_service.XhsError as err:
                xhs_notice = str(err)
                print(f"[RedNote] XhsError for keyword '{kw}': {err}")
                if "Cookie" in str(err):
                    break
            except Exception as exc:
                print(f"[RedNote] Search error/timeout for keyword '{kw}': {exc!r}")
                continue
        return []

    dy_results, bili_results, xhs_results = await asyncio.gather(
        _platform_search(douyin_service.search_videos, bool(chosen & {"all", "douyin"})),
        _platform_search(bilibili_service.search_videos, bool(chosen & {"all", "bilibili"})),
        _safe_xhs_search(),
        return_exceptions=True,
    )

    if isinstance(dy_results, Exception):
        dy_results = []
    if isinstance(bili_results, Exception):
        bili_results = []
    if isinstance(xhs_results, Exception):
        xhs_results = []

    # Interleave results so every platform appears prominently in "all" mode
    combined: List[Dict[str, Any]] = []
    platform_lists = [dy_results, bili_results, xhs_results]
    for i in range(max((len(lst) for lst in platform_lists), default=0)):
        for lst in platform_lists:
            if i < len(lst):
                combined.append(lst[i])

    return {
        "query": raw_query,
        "keyword": search_keyword,
        "zh_keywords": groups,
        "platform": platform_norm,
        "page": page,
        "douyin_count": len(dy_results),
        "bilibili_count": len(bili_results),
        "xhs_count": len(xhs_results),
        "xhs_notice": xhs_notice,
        "has_xhs_cookie": bool(xhs_service.get_xhs_cookie()),
        "total_count": len(combined),
        "items": combined,
    }


@app.post("/api/shopee-analyze")
async def analyze_shopee_and_search(payload: ShopeeAnalyzeRequest):
    raw_url = (payload.url or "").strip()
    if not raw_url:
        raise HTTPException(
            status_code=400,
            detail="กรุณาวางลิงก์สินค้า Shopee (รองรับทั้งลิงก์เต็ม ลิงก์หน้าเว็บ และลิงก์ย่อ s.shopee.co.th)",
        )
    try:
        product = await fetch_shopee_product_info(
            raw_input=raw_url,
            custom_keyword=payload.custom_keyword or "",
            use_ai_keywords=payload.use_ai_keywords,
            api_key=payload.api_key or "",
            openrouter_api_key=payload.openrouter_api_key or "",
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ไม่สามารถอ่านข้อมูลลิงก์ Shopee ได้: {exc}")

    if payload.skip_search:
        return {
            "product": product,
            "search": {
                "keyword": product.get("zh_keyword") or "",
                "zh_keywords": product.get("zh_keywords") or [],
                "items": [],
            },
        }

    zh_keyword = (product.get("zh_keyword") or product.get("thai_keyword") or "").strip()
    search_data = await search_videos(
        q=zh_keyword,
        platform=payload.platform or "all",
        page=1,
        limit=payload.limit or 45,
        single=True,
    )
    return {
        "product": product,
        "search": search_data,
    }


@app.post("/api/ai-keywords")
async def api_ai_keywords(payload: AiKeywordsRequest):
    title = (payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="กรุณาระบุชื่อสินค้า")
    kw_info = await build_chinese_search_keywords(
        title=title,
        description=payload.description or "",
        categories=payload.categories,
        attributes=payload.attributes,
        use_ai=True,
        api_key=payload.api_key or "",
        openrouter_api_key=payload.openrouter_api_key or "",
    )
    return {"status": "ok", **kw_info}


@app.post("/api/resolve")
async def resolve_direct_url(payload: ResolveRequest):
    raw_text = (payload.url or "").strip()
    if not raw_text:
        raise HTTPException(status_code=400, detail="กรุณาวางลิงก์ URL หรือข้อความแชร์จากแอป")

    lower = raw_text.lower()
    if "shopee" in lower or "shp.ee" in lower:
        res = await analyze_shopee_and_search(ShopeeAnalyzeRequest(url=raw_text))
        return {**res, "is_shopee": True}

    if xhs_service.is_xhs_text(raw_text):
        try:
            return {"item": await xhs_service.resolve_note(raw_text)}
        except xhs_service.XhsError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    is_bilibili = any(k in lower for k in ["bilibili.com", "b23.tv", "bv1"])
    is_douyin = any(k in lower for k in ["douyin.com", "iesdouyin.com", "抖音"]) or bool(
        re.search(r"\b7\d{18}\b", raw_text)
    )

    if is_bilibili and not is_douyin:
        url_match = re.search(r"https?://[^\s\"'<>]+", raw_text)
        target = url_match.group(0) if url_match else raw_text
        item = await bilibili_service.resolve_url(target)
        if not item:
            raise HTTPException(status_code=404, detail="ไม่พบข้อมูลวิดีโอ Bilibili จากลิงก์ที่ระบุ")
        return {"item": item}

    if is_douyin:
        item = await douyin_service.resolve_url(raw_text)
        if not item:
            raise HTTPException(
                status_code=404,
                detail="ไม่สามารถดึงข้อมูลคลิป Douyin นี้ได้ (ลิงก์อาจไม่ถูกต้องหรือคลิปถูกลบ)",
            )
        return {"item": item}

    # Try both if ambiguous
    dy_item = await douyin_service.resolve_url(raw_text)
    if dy_item:
        return {"item": dy_item}

    bili_item = await bilibili_service.resolve_url(raw_text)
    if bili_item:
        return {"item": bili_item}

    raise HTTPException(
        status_code=400,
        detail="ไม่รองรับลิงก์นี้ กรุณาวางลิงก์จาก Douyin (v.douyin.com / douyin.com) หรือ Bilibili (bilibili.com / b23.tv)",
    )


@app.get("/api/proxy-image")
async def proxy_image(url: str = Query(...)):
    url = (url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    if not url or not url.startswith("http"):
        raise HTTPException(status_code=400, detail="Invalid image URL")

    headers = {
        "User-Agent": USER_AGENT,
        "Referer": get_referer_for_url(url),
    }
    try:
        async with guarded_client(headers=headers, follow_redirects=True, timeout=12.0) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail="Image fetch failed")
            content_type = resp.headers.get("content-type", "image/jpeg")
            return Response(
                content=resp.content,
                media_type=content_type,
                headers={"Cache-Control": "public, max-age=86400"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


async def _get_bilibili_preview_url(bvid: str) -> Optional[str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": f"https://www.bilibili.com/video/{bvid}",
    }
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=12.0) as client:
        r_view = await client.get(
            "https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid}
        )
        if r_view.status_code != 200:
            return None
        vdata = r_view.json().get("data") or {}
        cid = vdata.get("cid")
        if not cid:
            return None

        r_play = await client.get(
            "https://api.bilibili.com/x/player/playurl",
            params={
                "bvid": bvid,
                "cid": cid,
                "qn": 64,
                "fnval": 1,
                "platform": "html5",
                "high_quality": 1,
            },
        )
        if r_play.status_code != 200:
            return None
        durl = (r_play.json().get("data") or {}).get("durl") or []
        if durl and durl[0].get("url"):
            return durl[0]["url"]
    return None


async def _xhs_video_url(note_id: str, hint_url: str = "") -> str:
    """RedNote video file URL (hint = CDN URL or the note page URL with its xsec_token)."""
    try:
        return await xhs_service.get_video_url(note_id, hint_url)
    except xhs_service.XhsError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/stream")
async def stream_video(
    request: Request,
    platform: str = Query(...),
    id: str = Query(...),
    direct_url: str = Query(""),
):
    plat = platform.lower().strip()
    stream_target = direct_url.strip()

    if plat == "douyin":
        if not stream_target or "douyin.com/video/" in stream_target:
            detail = await douyin_service.get_video_detail(id)
            if not detail or not detail.get("direct_video_url"):
                raise HTTPException(status_code=404, detail="ไม่พบลิงก์สตรีมของวิดีโอ Douyin นี้")
            stream_target = detail["direct_video_url"]
        referer = "https://www.douyin.com/"
    elif plat == "xhs":
        stream_target = await _xhs_video_url(id, stream_target)
        referer = "" if xhs_service.is_video_cdn_url(stream_target) else xhs_service.REFERER
    elif plat == "bilibili":
        bili_mp4 = await bilibili_service.get_preview_mp4_url(id)
        if not bili_mp4:
            raise HTTPException(status_code=404, detail="ไม่พบลิงก์สตรีมของวิดีโอ Bilibili นี้")
        stream_target = bili_mp4
        referer = f"https://www.bilibili.com/video/{id}"
    else:
        raise HTTPException(status_code=400, detail="Unsupported platform")

    req_headers = {
        "User-Agent": USER_AGENT,
    }
    if referer:
        req_headers["Referer"] = referer
    if "range" in request.headers:
        req_headers["Range"] = request.headers["range"]

    client = guarded_client(follow_redirects=True, timeout=30.0)
    req = client.build_request("GET", stream_target, headers=req_headers)
    try:
        resp = await client.send(req, stream=True)
    except Exception as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"Stream fetch failed: {exc}")

    response_headers = {
        "Accept-Ranges": "bytes",
    }
    for h in ["content-length", "content-range", "content-type"]:
        if h in resp.headers:
            response_headers[h] = resp.headers[h]

    async def _iter_stream():
        try:
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(
        _iter_stream(),
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type", "video/mp4"),
        headers=response_headers,
    )


@app.get("/api/download")
async def download_video(
    platform: str = Query(...),
    id: str = Query(...),
    title: str = Query("video"),
    audio_only: bool = Query(False),
    direct_url: str = Query(""),
):
    plat = platform.lower().strip()
    safe_title = sanitize_filename(f"[{plat.upper()}] {title}_{id}")
    ext = "mp3" if audio_only else "mp4"
    encoded_filename = quote(f"{safe_title}.{ext}")

    xhs_video = await _xhs_video_url(id, direct_url) if plat == "xhs" else ""
    if plat == "xhs" and not audio_only:
        client = guarded_client(follow_redirects=True, timeout=60.0)
        xhs_req_headers = {"User-Agent": USER_AGENT}
        if not xhs_service.is_video_cdn_url(xhs_video):
            xhs_req_headers["Referer"] = xhs_service.REFERER
        req = client.build_request("GET", xhs_video, headers=xhs_req_headers)
        try:
            resp = await client.send(req, stream=True)
        except Exception as exc:
            await client.aclose()
            raise HTTPException(status_code=502, detail=f"ดาวน์โหลดไม่สำเร็จ: {exc}")
        if resp.status_code >= 400:
            await resp.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail=f"ดาวน์โหลดไม่สำเร็จ (HTTP {resp.status_code})")

        async def _iter_xhs():
            try:
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    yield chunk
            finally:
                await resp.aclose()
                await client.aclose()

        xhs_headers = {"Content-Disposition": "attachment; filename*=UTF-8''" + encoded_filename}
        if "content-length" in resp.headers:
            xhs_headers["Content-Length"] = resp.headers["content-length"]
        return StreamingResponse(_iter_xhs(), media_type="video/mp4", headers=xhs_headers)

    if plat == "douyin" and not audio_only:
        detail = await douyin_service.get_video_detail(id)
        if detail and detail.get("direct_video_url"):
            stream_target = detail["direct_video_url"]
            client = httpx.AsyncClient(follow_redirects=True, timeout=60.0)
            req = client.build_request(
                "GET",
                stream_target,
                headers={"User-Agent": USER_AGENT, "Referer": "https://www.douyin.com/"},
            )
            resp = await client.send(req, stream=True)
            headers = {
                "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            }
            if "content-length" in resp.headers:
                headers["Content-Length"] = resp.headers["content-length"]

            async def _iter_dl():
                try:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        yield chunk
                finally:
                    await resp.aclose()
                    await client.aclose()

            return StreamingResponse(
                _iter_dl(),
                media_type="video/mp4",
                headers=headers,
            )

    # For Bilibili (or Douyin / RedNote audio extraction), use yt-dlp + ffmpeg
    if plat == "bilibili":
        target_url = f"https://www.bilibili.com/video/{id}"
    elif plat == "xhs":
        target_url = xhs_video
    else:
        detail = await douyin_service.get_video_detail(id)
        target_url = (
            detail.get("direct_video_url")
            if detail and detail.get("direct_video_url")
            else f"https://www.douyin.com/video/{id}"
        )

    file_path, err = await download_with_ytdlp(
        url=target_url,
        title=safe_title,
        cookie_str=douyin_service.get_user_cookie(),
        audio_only=audio_only,
    )
    if not file_path or not file_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"ดาวน์โหลดไม่สำเร็จ: {err or 'Unknown error'}",
        )

    return FileResponse(
        path=str(file_path),
        filename=f"{safe_title}.{file_path.suffix.lstrip('.')}",
        media_type="audio/mpeg" if audio_only else "video/mp4",
        # The browser keeps its own copy in Downloads; drop ours once it is sent.
        background=BackgroundTask(lambda: file_path.unlink(missing_ok=True)),
    )


@app.get("/api/channels")
async def api_list_channels(check: bool = Query(False)):
    if check:
        return await refresh_all_channels()
    return list_channels()


@app.post("/api/channels")
async def api_add_channel(payload: AddChannelRequest):
    cookie = (payload.cookie or "").strip()
    if not cookie:
        return JSONResponse(status_code=400, content={"error": "ต้องแนบค่า cookie"})
    try:
        channel = await add_channel(cookie=cookie, label=payload.label or "")
        return channel
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={"error": f"เพิ่มช่องทางไม่สำเร็จ ตรวจสอบว่า cookie ยังไม่หมดอายุ: {exc}"},
        )


@app.post("/api/channels/{channel_id}/refresh")
async def api_refresh_channel(channel_id: str):
    updated, err = await refresh_channel(channel_id)
    if not updated and err == "ไม่พบช่องทางนี้":
        return JSONResponse(status_code=404, content={"error": err})
    if err:
        return JSONResponse(
            status_code=502,
            content={"error": err, "channel": updated},
        )
    return updated


@app.patch("/api/channels/{channel_id}")
async def api_patch_channel(channel_id: str, payload: UpdateChannelLabelRequest):
    label = (payload.label or "").strip()
    if not label:
        return JSONResponse(status_code=400, content={"error": "ชื่อเรียกห้ามว่าง"})
    updated = update_channel_label(channel_id, label)
    if not updated:
        return JSONResponse(status_code=404, content={"error": "ไม่พบช่องทางนี้"})
    return updated


@app.delete("/api/channels/{channel_id}")
async def api_delete_channel(channel_id: str):
    ok = remove_channel(channel_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": "ไม่พบช่องทางนี้"})
    return {"ok": True}


@app.get("/api/settings")
async def get_settings():
    cookies = douyin_service._active_cookies()
    has_guest = bool(cookies.get("UIFID_TEMP") or cookies.get("uifid"))
    user_cookie = douyin_service.get_user_cookie()
    sh_cookie = get_shopee_cookie()
    return {
        "has_guest_session": has_guest,
        "has_user_cookie": bool(user_cookie),
        "has_shopee_cookie": bool(sh_cookie),
    }


@app.post("/api/settings")
async def save_settings(payload: SettingsRequest):
    douyin_service.set_user_cookie(payload.douyin_cookie)
    set_shopee_cookie(payload.shopee_cookie)
    return {
        "status": "ok",
        "has_user_cookie": bool(payload.douyin_cookie.strip()),
        "has_shopee_cookie": bool(payload.shopee_cookie.strip()),
    }


class XhsCookieRequest(BaseModel):
    cookie: Optional[str] = None
    proxy: Optional[str] = None


@app.get("/api/xhs/cookie")
async def api_xhs_cookie_status():
    # Never return the cookie itself — only whether one is saved
    return {
        "has_cookie": bool(xhs_service.get_xhs_cookie()),
        "proxy": xhs_service.get_xhs_proxy(),
    }


@app.post("/api/xhs/cookie")
async def api_save_xhs_cookie(payload: XhsCookieRequest):
    if payload.cookie is not None:
        xhs_service.set_xhs_cookie(payload.cookie)
    if payload.proxy is not None:
        xhs_service.set_xhs_proxy(payload.proxy)
    return {
        "has_cookie": bool(xhs_service.get_xhs_cookie()),
        "proxy": xhs_service.get_xhs_proxy(),
    }


@app.post("/api/mint-guest")
async def refresh_guest_session():
    cookies = await douyin_service.ensure_signing_cookies(force_refresh=True)
    has_guest = bool(cookies.get("UIFID_TEMP") or cookies.get("uifid"))
    return {"status": "ok", "has_guest_session": has_guest}


# ============================================================================
# PAGE 2: AI VIDEO MAKER STUDIO API ROUTES
# ============================================================================
class StudioConfigSaveRequest(BaseModel):
    gemini_api_keys: Optional[str | List[str]] = None
    openrouter_api_keys: Optional[str | List[str]] = None
    default_voice: Optional[str] = None
    preferences: Optional[Dict[str, Any]] = None


class StudioTestKeyRequest(BaseModel):
    api_key: str = ""
    openrouter_api_key: str = ""


class StudioShopeeInfoRequest(BaseModel):
    url: str
    use_ai_keywords: Optional[bool] = None
    api_key: str = ""
    openrouter_api_key: str = ""


class StudioGenerateRequest(BaseModel):
    product_title: str = ""
    product_description: str = ""
    target_duration: int = 20
    sales_angle: str = "podcast_ad"
    custom_header: str = ""
    custom_script: str = ""
    voice_name: str = "Puck"
    voice_gender: str = "Male"
    speed_rate: str = "+15%"
    api_key: str = ""
    openrouter_api_key: str = ""
    rewrite_script: bool = True


class StudioConvertMp4Request(BaseModel):
    video_data_url: str
    fps: int = 30


@app.get("/api/studio/config")
async def api_get_studio_config():
    cfg = load_studio_config()
    keys = cfg.get("gemini_api_keys") or []
    or_keys = cfg.get("openrouter_api_keys") or []
    return {
        "status": "ok",
        "gemini_api_keys": keys,
        "gemini_api_keys_text": "\n".join(keys),
        "key_count": len(keys),
        "openrouter_api_keys": or_keys,
        "openrouter_api_keys_text": "\n".join(or_keys),
        "openrouter_key_count": len(or_keys),
        "default_voice": cfg.get("default_voice", "Puck"),
        "preferences": cfg.get("preferences") or {},
        "voices": VOICE_CATALOG,
    }


@app.post("/api/studio/config")
async def api_save_studio_config(payload: StudioConfigSaveRequest):
    cfg = save_studio_config(
        gemini_keys_raw=payload.gemini_api_keys,
        default_voice=payload.default_voice,
        openrouter_keys_raw=payload.openrouter_api_keys,
        preferences=payload.preferences,
    )
    keys = cfg.get("gemini_api_keys") or []
    or_keys = cfg.get("openrouter_api_keys") or []
    return {
        "status": "ok",
        "gemini_api_keys": keys,
        "gemini_api_keys_text": "\n".join(keys),
        "key_count": len(keys),
        "openrouter_api_keys": or_keys,
        "openrouter_api_keys_text": "\n".join(or_keys),
        "openrouter_key_count": len(or_keys),
        "default_voice": cfg.get("default_voice", "Puck"),
        "preferences": cfg.get("preferences") or {},
    }


@app.post("/api/studio/test-key")
async def api_test_studio_key(payload: StudioTestKeyRequest):
    from services.video_studio_service import test_openrouter_api_key

    results: List[str] = []
    any_ok = False
    has_or = bool((payload.openrouter_api_key or "").strip())
    has_gem = bool((payload.api_key or "").strip())

    if has_or:
        or_ok, or_msg = await test_openrouter_api_key(payload.openrouter_api_key)
        any_ok = any_ok or or_ok
        results.append(or_msg)
    if has_gem or not has_or:
        gem_ok, gem_msg = await test_gemini_api_key(payload.api_key)
        any_ok = any_ok or gem_ok
        results.append(gem_msg)

    return {
        "status": "ok" if any_ok else "error",
        "valid": any_ok,
        "message": " | ".join(results),
    }


@app.post("/api/studio/shopee-info")
async def api_studio_shopee_info(payload: StudioShopeeInfoRequest):
    raw_url = (payload.url or "").strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="กรุณาวางลิงก์สินค้า Shopee")
    try:
        product = await fetch_shopee_product_info(
            raw_input=raw_url,
            use_ai_keywords=payload.use_ai_keywords,
            api_key=payload.api_key or "",
            openrouter_api_key=payload.openrouter_api_key or "",
        )
        return {"status": "ok", "product": product}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ไม่สามารถดึงข้อมูลสินค้า Shopee ได้: {exc}")


@app.post("/api/studio/generate-script")
async def api_studio_generate_script(payload: StudioGenerateRequest):
    try:
        v_gender = payload.voice_gender
        for v in VOICE_CATALOG:
            if v["id"] == payload.voice_name:
                v_gender = v.get("gender", v_gender)
                break
        script_res = await generate_product_review_script(
            product_title=payload.product_title,
            product_description=payload.product_description,
            target_duration=payload.target_duration,
            sales_angle=payload.sales_angle,
            custom_header=payload.custom_header,
            voice_gender=v_gender,
            api_key=payload.api_key,
            openrouter_api_key=payload.openrouter_api_key,
        )
        return {"status": "ok", **script_res}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"คิดบทพูดไม่สำเร็จ: {exc}")


@app.post("/api/studio/generate-all")
async def api_studio_generate_all(payload: StudioGenerateRequest):
    try:
        # Resolve voice gender from catalog if not specified or to ensure exact match
        v_gender = payload.voice_gender
        for v in VOICE_CATALOG:
            if v["id"] == payload.voice_name:
                v_gender = v.get("gender", v_gender)
                break

        if payload.rewrite_script or not (payload.custom_script or "").strip():
            script_res = await generate_product_review_script(
                product_title=payload.product_title,
                product_description=payload.product_description,
                target_duration=payload.target_duration,
                sales_angle=payload.sales_angle,
                custom_header=payload.custom_header,
                voice_gender=v_gender,
                api_key=payload.api_key,
                openrouter_api_key=payload.openrouter_api_key,
            )
            short_headline = script_res["short_headline"]
            spoken_script = script_res["spoken_script"]
            scenes = script_res["scenes"]
            model_used = script_res["model_used"]
        else:
            spoken_script = payload.custom_script.strip()
            scenes = smart_split_scenes(spoken_script, target_sec=payload.target_duration)
            short_headline = (payload.custom_header or payload.product_title[:20] or "รีวิวของเด็ดต้องมี!").strip()
            model_used = "manual-script"

        voice_res = await synthesize_voiceover_and_timings(
            scenes=scenes,
            spoken_script=spoken_script,
            voice_name=payload.voice_name,
            speed_rate=payload.speed_rate,
            sales_angle=payload.sales_angle,
            api_key=payload.api_key,
            openrouter_api_key=payload.openrouter_api_key,
        )

        return {
            "status": "ok",
            "short_headline": short_headline,
            "spoken_script": voice_res["spoken_script"],
            "scenes": voice_res["scenes"],
            "audio_base64": voice_res["audio_base64"],
            "mime_type": voice_res["mime_type"],
            "audio_duration": voice_res["audio_duration"],
            "engine": voice_res["engine"],
            "fallback_notice": voice_res["fallback_notice"],
            "model_used": model_used,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"สร้างบทและเสียงพากย์ไม่สำเร็จ: {exc}")


_CLIP_LOCKS: Dict[str, asyncio.Lock] = {}
_CLIP_PROGRESS: Dict[str, Dict[str, Any]] = {}


def _clip_cache_key_and_path(platform: str, id: str) -> tuple[str, Path]:
    stem = cache_service.clip_stem(platform, id)
    return stem, CLIP_CACHE_DIR / f"{stem}.mp4"


def _make_clip_thumb(video: Path, thumb: Path) -> bool:
    """Grab one frame of a cached clip as a small JPG (used when the site's cover is missing/expired)."""
    import subprocess

    from services.video_studio_service import get_ffmpeg_binary

    tmp = thumb.with_suffix(".tmp.jpg")
    for seek in ("0.8", "0"):
        try:
            subprocess.run(
                [get_ffmpeg_binary(), "-y", "-ss", seek, "-i", str(video), "-frames:v", "1",
                 "-vf", "scale=240:-2", "-q:v", "5", str(tmp)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            continue
        if tmp.exists() and tmp.stat().st_size > 500:
            tmp.replace(thumb)
            return True
    tmp.unlink(missing_ok=True)
    return False


@app.get("/api/studio/clip-thumb")
async def api_studio_clip_thumb(platform: str = Query(...), id: str = Query(...)):
    stem, video = _clip_cache_key_and_path(platform, id)
    thumb = CLIP_CACHE_DIR / f"{stem}.jpg"
    if not thumb.exists():
        if not video.exists() or video.stat().st_size <= 10000:
            raise HTTPException(status_code=404, detail="คลิปยังโหลดไม่เสร็จ")
        if not await asyncio.to_thread(_make_clip_thumb, video, thumb):
            raise HTTPException(status_code=500, detail="สร้างภาพปกไม่สำเร็จ")
    return FileResponse(path=str(thumb), media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/studio/clip-progress")
async def api_studio_clip_progress(
    platform: str = Query(...),
    id: str = Query(...),
):
    lock_key, cached_path = _clip_cache_key_and_path(platform, id)
    if cached_path.exists() and cached_path.stat().st_size > 10000:
        sz = cached_path.stat().st_size
        return {"status": "done", "loaded": sz, "total": sz, "pct": 100}
    prog = _CLIP_PROGRESS.get(lock_key)
    if prog:
        return prog
    return {"status": "pending", "loaded": 0, "total": 0, "pct": 0}


@app.get("/api/studio/clip-file")
async def api_studio_clip_file(
    platform: str = Query(...),
    id: str = Query(...),
    direct_url: str = Query(""),
):
    plat = platform.lower().strip()
    lock_key, cached_path = _clip_cache_key_and_path(plat, id)

    if cached_path.exists() and cached_path.stat().st_size > 10000:
        sz = cached_path.stat().st_size
        _CLIP_PROGRESS[lock_key] = {"status": "done", "loaded": sz, "total": sz, "pct": 100}
        cache_service.touch(cached_path)
        return FileResponse(
            path=str(cached_path),
            media_type="video/mp4",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    if lock_key not in _CLIP_LOCKS:
        _CLIP_LOCKS[lock_key] = asyncio.Lock()

    async with _CLIP_LOCKS[lock_key]:
        if cached_path.exists() and cached_path.stat().st_size > 10000:
            sz = cached_path.stat().st_size
            _CLIP_PROGRESS[lock_key] = {"status": "done", "loaded": sz, "total": sz, "pct": 100}
            return FileResponse(
                path=str(cached_path),
                media_type="video/mp4",
                headers={"Cache-Control": "public, max-age=3600"},
            )

        stream_target = direct_url.strip()
        if plat == "douyin":
            if not stream_target or "douyin.com/video/" in stream_target:
                detail = await douyin_service.get_video_detail(id)
                if not detail or not detail.get("direct_video_url"):
                    raise HTTPException(status_code=404, detail="ไม่พบลิงก์วิดีโอ Douyin นี้")
                stream_target = detail["direct_video_url"]
            referer = "https://www.douyin.com/"
        elif plat == "xhs":
            stream_target = await _xhs_video_url(id, stream_target)
            referer = "" if xhs_service.is_video_cdn_url(stream_target) else xhs_service.REFERER
        elif plat == "bilibili":
            bili_mp4 = await bilibili_service.get_preview_mp4_url(id)
            if not bili_mp4:
                raise HTTPException(status_code=404, detail="ไม่พบลิงก์วิดีโอ Bilibili นี้")
            stream_target = bili_mp4
            referer = f"https://www.bilibili.com/video/{id}"
        else:
            raise HTTPException(status_code=400, detail="Unsupported platform")

        req_headers = {
            "User-Agent": USER_AGENT,
        }
        if referer:
            req_headers["Referer"] = referer
        tmp_path = cached_path.with_suffix(".part")
        _CLIP_PROGRESS[lock_key] = {"status": "downloading", "loaded": 0, "total": 0, "pct": 0}
        try:
            async with guarded_client(follow_redirects=True, timeout=45.0) as client:
                async with client.stream("GET", stream_target, headers=req_headers) as resp:
                    if resp.status_code >= 400:
                        raise HTTPException(status_code=502, detail="ดาวน์โหลดไฟล์คลิปต้นฉบับไม่สำเร็จ")
                    total_bytes = int(resp.headers.get("content-length") or 0)
                    loaded_bytes = 0
                    _CLIP_PROGRESS[lock_key] = {
                        "status": "downloading",
                        "loaded": 0,
                        "total": total_bytes,
                        "pct": 0,
                    }
                    with open(tmp_path, "wb") as f:
                        async for chunk in resp.aiter_bytes(chunk_size=131072):
                            f.write(chunk)
                            loaded_bytes += len(chunk)
                            pct = min(99, int(loaded_bytes * 100 / total_bytes)) if total_bytes > 0 else 0
                            _CLIP_PROGRESS[lock_key] = {
                                "status": "downloading",
                                "loaded": loaded_bytes,
                                "total": total_bytes,
                                "pct": pct,
                            }
            if tmp_path.exists() and tmp_path.stat().st_size > 10000:
                tmp_path.replace(cached_path)
                sz = cached_path.stat().st_size
                _CLIP_PROGRESS[lock_key] = {"status": "done", "loaded": sz, "total": sz, "pct": 100}
        except Exception as exc:
            _CLIP_PROGRESS[lock_key] = {"status": "error", "loaded": 0, "total": 0, "pct": 0, "detail": str(exc)}
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise HTTPException(status_code=502, detail=str(exc))

        return FileResponse(
            path=str(cached_path),
            media_type="video/mp4",
            headers={"Cache-Control": "public, max-age=3600"},
        )


class StudioCensorRequest(BaseModel):
    platform: str
    id: str
    direct_url: str = ""
    force: bool = True


@app.get("/api/studio/censor-progress")
async def api_studio_censor_progress(
    platform: str = Query(...),
    id: str = Query(...),
):
    from services.censor_service import get_censor_progress

    lock_key, _ = _clip_cache_key_and_path(platform, id)
    return get_censor_progress(lock_key)


@app.get("/api/studio/censored-file")
async def api_studio_censored_file(key: str = Query(...)):
    safe_key = re.sub(r"[^a-zA-Z0-9_\-]", "", key)[:80]
    if not safe_key:
        raise HTTPException(status_code=400, detail="Invalid clip key")
    censored_path = CLIP_CACHE_DIR / f"{safe_key}.censored.mp4"
    if not censored_path.exists() or censored_path.stat().st_size <= 10000:
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์คลิปที่เซนเซอร์แล้ว")
    cache_service.touch(censored_path)
    return FileResponse(
        path=str(censored_path),
        media_type="video/mp4",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/studio/censor-chinese")
async def api_studio_censor_chinese(payload: StudioCensorRequest):
    import time
    from services.censor_service import censor_and_render_video

    lock_key, cached_path = _clip_cache_key_and_path(payload.platform, payload.id)
    if not cached_path.exists() or cached_path.stat().st_size <= 10000:
        await api_studio_clip_file(platform=payload.platform, id=payload.id, direct_url=payload.direct_url)
    if not cached_path.exists():
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์คลิปสำหรับสแกนภาษาจีน")

    json_cache_path = cached_path.with_suffix(".censor.json")
    censored_path = CLIP_CACHE_DIR / f"{lock_key}.censored.mp4"
    try:
        result = await asyncio.to_thread(
            censor_and_render_video,
            str(cached_path),
            censored_path,
            lock_key,
            json_cache_path,
            payload.force,
        )
        return {
            **result,
            "censored_url": f"/api/studio/censored-file?key={quote(lock_key)}&v={int(time.time())}",
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"เซนเซอร์ภาษาจีนไม่สำเร็จ: {exc}")


@app.post("/api/studio/censor-chinese-upload")
async def api_studio_censor_chinese_upload(
    file: UploadFile = File(...),
    clip_key: str = Form(""),
):
    import time, uuid
    from services.censor_service import censor_and_render_video

    safe_key = re.sub(r"[^a-zA-Z0-9_\-]", "", clip_key)[:60] or f"pc_{uuid.uuid4().hex[:12]}"
    censored_path = CLIP_CACHE_DIR / f"{safe_key}.censored.mp4"
    with tempfile.TemporaryDirectory(prefix="censor_upload_") as tmpdir:
        in_path = os.path.join(tmpdir, "clip.mp4")
        with open(in_path, "wb") as f:
            while chunk := await file.read(1024 * 1024):
                f.write(chunk)
        try:
            result = await asyncio.to_thread(
                censor_and_render_video,
                in_path,
                censored_path,
                safe_key,
                None,
                True,
            )
            return {
                **result,
                "censored_url": f"/api/studio/censored-file?key={quote(safe_key)}&v={int(time.time())}",
            }
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"เซนเซอร์ภาษาจีนไม่สำเร็จ: {exc}")


# ---------------------------------------------------------------- frame-by-frame render
def _frame_source_path(kind: str, key: str, platform: str, id: str) -> Path:
    if kind == "censored":
        safe_key = re.sub(r"[^a-zA-Z0-9_\-]", "", key)[:80]
        path = CLIP_CACHE_DIR / f"{safe_key}.censored.mp4"
    else:
        _, path = _clip_cache_key_and_path(platform, id)
    if not path.exists() or path.stat().st_size <= 10000:
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์คลิปในเครื่อง")
    return path


@app.get("/api/studio/clip-frames")
async def api_studio_clip_frames(
    kind: str = Query("clip"),
    key: str = Query(""),
    platform: str = Query(""),
    id: str = Query(""),
    start: float = Query(0.0),
    dur: float = Query(3.0),
    fps: int = Query(30),
    width: int = Query(720),
):
    """JPEG frames (concatenated) of one cut, decoded by ffmpeg for the frame-by-frame render."""
    path = _frame_source_path(kind, key, platform, id)
    cache_service.touch(path)
    return StreamingResponse(
        frame_render_service.clip_frames(path, start, dur, fps, width),
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/studio/frame-render/start")
async def api_studio_frame_render_start(fps: int = Form(30), codec: str = Form("mjpeg")):
    job = await asyncio.to_thread(frame_render_service.start_job, fps, codec)
    return {"job_id": job.id, "fps": job.fps, "codec": job.codec}


@app.post("/api/studio/frame-render/{job_id}/frames")
async def api_studio_frame_render_frames(job_id: str, request: Request):
    job = frame_render_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="ไม่พบงานเรนเดอร์")
    data = await request.body()
    try:
        await asyncio.to_thread(job.write, data)
    except Exception as exc:
        frame_render_service.drop_job(job_id)
        raise HTTPException(status_code=500, detail=str(exc))
    return {"ok": True}


@app.post("/api/studio/frame-render/{job_id}/cancel")
async def api_studio_frame_render_cancel(job_id: str):
    await asyncio.to_thread(frame_render_service.drop_job, job_id)
    return {"ok": True}


@app.post("/api/studio/frame-render/{job_id}/finish")
async def api_studio_frame_render_finish(
    job_id: str,
    duration: float = Form(...),
    audio: Optional[UploadFile] = File(None),
    save_name: str = Form(""),
    return_body: bool = Form(True),
):
    job = frame_render_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="ไม่พบงานเรนเดอร์")
    try:
        audio_path = None
        if audio is not None:
            audio_path = os.path.join(job.dir, "voice_input")
            with open(audio_path, "wb") as f:
                while chunk := await audio.read(1024 * 1024):
                    f.write(chunk)
            if os.path.getsize(audio_path) == 0:
                audio_path = None
        out_path = await asyncio.to_thread(job.finish, audio_path, duration)

        saved_path = ""
        save_error = ""
        if save_name.strip():
            try:
                saved_path = str(await asyncio.to_thread(batch_service.save_to_output, out_path, save_name, "mp4"))
            except Exception as save_exc:
                save_error = str(save_exc)
                if not return_body:
                    raise HTTPException(status_code=500, detail=f"บันทึกไฟล์ลงโฟลเดอร์ไม่สำเร็จ: {save_exc}")
        if not return_body:
            return {"status": "ok", "saved_path": saved_path}
        with open(out_path, "rb") as f:
            mp4_bytes = f.read()
        headers = {"Content-Disposition": 'attachment; filename="ai-review-video.mp4"'}
        if saved_path:
            headers["X-Saved-Path"] = quote(saved_path)
        if save_error:
            headers["X-Save-Error"] = quote(save_error)
        return Response(content=mp4_bytes, media_type="video/mp4", headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        await asyncio.to_thread(frame_render_service.drop_job, job_id)


@app.post("/api/studio/convert-mp4")
async def api_studio_convert_mp4(payload: StudioConvertMp4Request):
    try:
        mp4_bytes = await asyncio.to_thread(
            convert_video_data_url_to_mp4,
            payload.video_data_url,
            payload.fps,
        )
        return Response(
            content=mp4_bytes,
            media_type="video/mp4",
            headers={
                "Content-Disposition": 'attachment; filename="ai-review-video.mp4"',
            },
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/studio/convert-mp4-file")
async def api_studio_convert_mp4_file(
    file: UploadFile = File(...),
    fps: int = Form(30),
    save_name: str = Form(""),
    return_body: bool = Form(True),
):
    """
    Accepts multipart/form-data upload of recorded WebM/MP4 blob directly.
    Streams directly to disk in chunks to avoid memory spikes, then converts via FFmpeg.

    save_name: also copy the MP4 into the chosen output folder (X-Saved-Path header, URL-encoded).
    return_body=false: answer with JSON {saved_path} only (page 3 batch render).
    """
    with tempfile.TemporaryDirectory(prefix="studio_upload_") as tmpdir:
        in_path = os.path.join(tmpdir, "in_recording.webm")
        out_path = os.path.join(tmpdir, "out_final.mp4")
        try:
            with open(in_path, "wb") as f:
                while chunk := await file.read(1024 * 1024):
                    f.write(chunk)

            await asyncio.to_thread(convert_video_file_to_mp4, in_path, out_path, fps)

            saved_path = ""
            save_error = ""
            if save_name.strip():
                try:
                    saved_path = str(await asyncio.to_thread(batch_service.save_to_output, out_path, save_name, "mp4"))
                except Exception as save_exc:
                    save_error = str(save_exc)
                    if not return_body:
                        raise HTTPException(status_code=500, detail=f"บันทึกไฟล์ลงโฟลเดอร์ไม่สำเร็จ: {save_exc}")

            if not return_body:
                return {"status": "ok", "saved_path": saved_path}

            with open(out_path, "rb") as f:
                mp4_bytes = f.read()

            headers = {"Content-Disposition": 'attachment; filename="ai-review-video.mp4"'}
            if saved_path:
                headers["X-Saved-Path"] = quote(saved_path)
            if save_error:
                headers["X-Save-Error"] = quote(save_error[:300])
            return Response(content=mp4_bytes, media_type="video/mp4", headers=headers)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"แปลงไฟล์ MP4 ไม่สำเร็จ: {exc}")


# ---------------------------------------------------------------------------
# Output folder (shared by page 2 & page 3)
# ---------------------------------------------------------------------------
class OutputDirRequest(BaseModel):
    path: str = ""


@app.get("/api/studio/output-dir")
async def api_get_output_dir():
    p = batch_service.get_output_dir()
    return {"status": "ok", "path": str(p), "exists": p.exists()}


@app.post("/api/studio/output-dir")
async def api_set_output_dir(payload: OutputDirRequest):
    try:
        p = await asyncio.to_thread(batch_service.set_output_dir, payload.path)
        return {"status": "ok", "path": str(p), "exists": True}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"ใช้โฟลเดอร์นี้ไม่ได้: {exc}")


@app.post("/api/studio/pick-output-dir")
async def api_pick_output_dir():
    current = str(batch_service.get_output_dir())
    try:
        chosen = await asyncio.to_thread(batch_service.pick_folder_dialog, current)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not chosen:
        return {"status": "cancelled", "path": current}
    p = await asyncio.to_thread(batch_service.set_output_dir, chosen)
    return {"status": "ok", "path": str(p), "exists": True}


@app.post("/api/studio/open-output")
async def api_open_output(payload: OutputDirRequest):
    target = Path(payload.path) if payload.path.strip() else batch_service.get_output_dir()
    out_dir = batch_service.get_output_dir().resolve()
    try:
        resolved = target.resolve()
        # only ever open the output folder itself or a file inside it
        if resolved != out_dir and out_dir not in resolved.parents:
            resolved = out_dir
        await asyncio.to_thread(batch_service.open_in_explorer, resolved)
        return {"status": "ok"}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"เปิดโฟลเดอร์ไม่สำเร็จ: {exc}")


# ---------------------------------------------------------------------------
# Page 3: batch projects (ทำหลายคลิป)
# ---------------------------------------------------------------------------
class BatchSaveRequest(BaseModel):
    projects: List[Dict[str, Any]] = []
    defaults: Dict[str, Any] = {}


class BatchAudioRequest(BaseModel):
    mime: str = "audio/mpeg"
    audio_base64: str


class ClipPrefetchRequest(BaseModel):
    platform: str
    id: str
    direct_url: str = ""


@app.get("/api/batch/projects")
async def api_batch_get_projects():
    return {"status": "ok", **batch_service.load_projects()}


@app.put("/api/batch/projects")
async def api_batch_save_projects(payload: BatchSaveRequest):
    def _save() -> None:
        old = batch_service.load_projects().get("projects") or []
        batch_service.save_projects(payload.projects, payload.defaults)
        cache_service.drop_after_project_change(old, payload.projects)

    await asyncio.to_thread(_save)
    return {"status": "ok"}


@app.get("/api/cache/status")
async def api_cache_status():
    return {"status": "ok", **(await asyncio.to_thread(cache_service.status))}


@app.post("/api/cache/cleanup")
async def api_cache_cleanup():
    result = await asyncio.to_thread(cache_service.run_cleanup)
    return {"status": "ok", **result, **(await asyncio.to_thread(cache_service.status))}


@app.put("/api/batch/audio/{project_id}")
async def api_batch_save_audio(project_id: str, payload: BatchAudioRequest):
    try:
        await asyncio.to_thread(batch_service.save_audio, project_id, payload.mime, payload.audio_base64)
        return {"status": "ok"}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@app.get("/api/batch/audio/{project_id}")
async def api_batch_get_audio(project_id: str):
    p = batch_service.audio_path(project_id)
    if not p or not p.exists():
        raise HTTPException(status_code=404, detail="ยังไม่มีเสียงพากย์")
    mime = {"mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "webm": "audio/webm",
            "aac": "audio/aac", "m4a": "audio/mp4"}.get(p.suffix.lstrip("."), "audio/mpeg")
    return FileResponse(path=str(p), media_type=mime, headers={"Cache-Control": "no-store"})


_PREFETCH_TASKS: Dict[str, asyncio.Task] = {}


@app.post("/api/studio/clip-prefetch")
async def api_studio_clip_prefetch(payload: ClipPrefetchRequest):
    """Start downloading a source clip into the local cache in the background (page 3 cards)."""
    lock_key, cached_path = _clip_cache_key_and_path(payload.platform, payload.id)
    if cached_path.exists() and cached_path.stat().st_size > 10000:
        return {"status": "done"}
    task = _PREFETCH_TASKS.get(lock_key)
    if task and not task.done():
        return {"status": "downloading"}

    async def _run():
        try:
            await api_studio_clip_file(platform=payload.platform, id=payload.id, direct_url=payload.direct_url)
        except Exception as exc:  # progress endpoint already reports the error
            print(f"[Batch] prefetch {lock_key} failed: {exc!r}")

    _PREFETCH_TASKS[lock_key] = asyncio.create_task(_run())
    return {"status": "downloading"}


@app.post("/api/studio/upload-clip")
async def api_studio_upload_clip(file: UploadFile = File(...)):
    """Store a clip uploaded from the PC in the clip cache so it works like a downloaded one."""
    import uuid

    clip_id = uuid.uuid4().hex[:16]
    _, cached_path = _clip_cache_key_and_path("pc", clip_id)
    tmp_path = cached_path.with_suffix(".part")
    with open(tmp_path, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            f.write(chunk)
    if tmp_path.stat().st_size <= 10000:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="ไฟล์วิดีโอเล็กเกินไปหรือเสียหาย")
    tmp_path.replace(cached_path)
    return {"status": "ok", "platform": "pc", "id": clip_id, "title": file.filename or "คลิปจากเครื่อง"}


# ---------------------------------------------------------------------------
# Page 4: Video Posting & Facebook Reels Manager (from VSO_ai)
# ---------------------------------------------------------------------------
class ReelsAssignRequest(BaseModel):
    jsonFiles: List[str] = []
    mode: str = "single"
    pageId: str = ""


class ReelsPublishRequest(BaseModel):
    jsonFiles: List[str] = []
    mode: str = "now"
    startAtMs: Optional[int] = None
    intervalMinutes: Optional[int] = None
    pageId: str = ""
    aiLabel: Optional[bool] = None


class ReelsPublishPagesRequest(BaseModel):
    pageIds: List[str] = []
    perPage: int = 3
    mode: str = "now"
    startAtMs: Optional[int] = None
    intervalMinutes: Optional[int] = None


class ReelsCancelScheduleRequest(BaseModel):
    jsonFiles: List[str] = []


class ReelsShopeeLinkRequest(BaseModel):
    jsonFile: str
    shopeeUrl: str
    api_key: str = ""
    openrouter_api_key: str = ""


class ReelsRegenCaptionRequest(BaseModel):
    jsonFile: str
    api_key: str = ""
    openrouter_api_key: str = ""


class ReelsUpdateCaptionRequest(BaseModel):
    jsonFile: str
    caption: str = ""


class ReelsDeleteRequest(BaseModel):
    jsonFile: str


class ReelsPageRequest(BaseModel):
    pageId: str = ""
    pageToken: str = ""
    pageName: str = ""


class ReelsExtHelloRequest(BaseModel):
    version: str = ""
    autoEnabled: bool = True


class ReelsExtResultRequest(BaseModel):
    jobId: str
    ok: bool = False
    error: str = ""
    postUrl: str = ""


class ReelsExtJobActionRequest(BaseModel):
    jobId: str


class ReelsTogglePageRequest(BaseModel):
    pageId: str
    disabled: bool


class ReelsSettingsRequest(BaseModel):
    fbIntervalMinutes: Optional[int] = None
    fbAfterPost: Optional[str] = None
    autoAssignPages: Optional[bool] = None
    aiLabel: Optional[bool] = None
    captionPrompt: Optional[str] = None


@app.get("/api/reels/state")
async def api_reels_state():
    return await asyncio.to_thread(reels_post_service.sync_library)


@app.post("/api/reels/sync")
async def api_reels_sync():
    return await asyncio.to_thread(reels_post_service.sync_library)


@app.post("/api/reels/upload")
async def api_reels_upload(
    files: List[UploadFile] = File(...),
    shopeeUrl: str = Form(""),
    api_key: str = Form(""),
    openrouter_api_key: str = Form(""),
):
    saved = []
    for f in files:
        content = await f.read()
        if len(content) < 4096:
            continue
        meta = await reels_post_service.save_uploaded_video(
            filename=f.filename or "video.mp4",
            content=content,
            shopee_url=shopeeUrl,
            api_key=api_key,
            openrouter_api_key=openrouter_api_key,
        )
        saved.append(meta)
    if not saved:
        raise HTTPException(status_code=400, detail="ไม่พบไฟล์วิดีโอที่ถูกต้องสำหรับอัปโหลด")
    return {"status": "ok", "uploaded": len(saved), "items": saved}


@app.get("/api/reels/video/{filename}")
async def api_reels_video(filename: str):
    out_dir = batch_service.get_output_dir().resolve()
    safe_name = Path(filename).name
    target = (out_dir / safe_name).resolve()
    if target.parent != out_dir or not target.exists() or target.suffix.lower() != ".mp4":
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์วิดีโอ")
    return FileResponse(str(target), media_type="video/mp4")


@app.post("/api/reels/assign-pages")
async def api_reels_assign_pages(payload: ReelsAssignRequest):
    updated = await asyncio.to_thread(
        reels_post_service.assign_pages, payload.jsonFiles, payload.mode, payload.pageId
    )
    return {"status": "ok", "updated": updated}


@app.post("/api/reels/auto-assign")
async def api_reels_auto_assign():
    updated = await asyncio.to_thread(reels_post_service.auto_assign_library_clips)
    return {"status": "ok", "updated": updated}


@app.post("/api/reels/set-shopee-link")
async def api_reels_set_shopee_link(payload: ReelsShopeeLinkRequest):
    try:
        meta = await reels_post_service.set_shopee_link_for_reel(
            json_file=payload.jsonFile,
            shopee_url=payload.shopeeUrl,
            api_key=payload.api_key,
            openrouter_api_key=payload.openrouter_api_key,
        )
        return {"status": "ok", **meta}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/regen-caption")
async def api_reels_regen_caption(payload: ReelsRegenCaptionRequest):
    try:
        meta = await reels_post_service.regen_caption_for_reel(
            json_file=payload.jsonFile,
            api_key=payload.api_key,
            openrouter_api_key=payload.openrouter_api_key,
        )
        return {"status": "ok", **meta}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/update-caption")
async def api_reels_update_caption(payload: ReelsUpdateCaptionRequest):
    try:
        meta = await asyncio.to_thread(
            reels_post_service.update_caption_for_reel, payload.jsonFile, payload.caption
        )
        return {"status": "ok", **meta}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/delete")
async def api_reels_delete(payload: ReelsDeleteRequest):
    try:
        await asyncio.to_thread(reels_post_service.delete_reel, payload.jsonFile)
        return {"status": "ok"}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/publish")
async def api_reels_publish(payload: ReelsPublishRequest):
    try:
        res = reels_post_service.start_publish_reels(
            json_files=payload.jsonFiles,
            mode=payload.mode,
            start_at_ms=payload.startAtMs,
            interval_minutes=payload.intervalMinutes,
        )
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/publish-pages")
async def api_reels_publish_pages(payload: ReelsPublishPagesRequest):
    try:
        res = reels_post_service.start_publish_pages(
            page_ids=payload.pageIds,
            per_page=payload.perPage,
            mode=payload.mode,
            start_at_ms=payload.startAtMs,
            interval_minutes=payload.intervalMinutes,
        )
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/cancel-schedule")
async def api_reels_cancel_schedule(payload: ReelsCancelScheduleRequest):
    try:
        res = await reels_post_service.cancel_scheduled_reels(payload.jsonFiles)
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/pages/test")
async def api_reels_test_page(payload: ReelsPageRequest):
    try:
        info = await reels_post_service.test_page_connection(payload.pageId, payload.pageToken)
        return {"status": "ok", "id": info["id"], "name": info["name"], "exchanged": info["exchanged"]}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/pages/add")
async def api_reels_add_page(payload: ReelsPageRequest):
    try:
        res = await reels_post_service.add_or_update_page(payload.pageId, payload.pageToken, payload.pageName)
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/reels/ext-publish")
async def api_reels_ext_publish(payload: ReelsPublishRequest):
    try:
        res = reels_post_service.enqueue_extension_posts(
            json_files=payload.jsonFiles,
            mode=payload.mode,
            start_at_ms=payload.startAtMs,
            interval_minutes=payload.intervalMinutes,
            ai_label=payload.aiLabel,
        )
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/ext/fb/hello")
async def api_ext_fb_hello(payload: ReelsExtHelloRequest):
    return reels_post_service.ext_hello(payload.model_dump())


@app.get("/ext/fb/queue")
async def api_ext_fb_queue():
    return await asyncio.to_thread(reels_post_service.ext_get_queue)


@app.post("/ext/fb/enqueue")
async def api_ext_fb_enqueue(payload: ReelsPublishRequest):
    try:
        res = reels_post_service.enqueue_extension_posts(
            json_files=payload.jsonFiles,
            mode=payload.mode,
            start_at_ms=payload.startAtMs,
            interval_minutes=payload.intervalMinutes,
            target_page_id=payload.pageId,
            ai_label=payload.aiLabel,
        )
        return {"status": "ok", **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/ext/fb/run-now")
async def api_ext_fb_run_now(payload: ReelsExtJobActionRequest):
    return reels_post_service.ext_run_now(payload.jobId)


@app.post("/ext/fb/cancel")
async def api_ext_fb_cancel(payload: ReelsExtJobActionRequest):
    return reels_post_service.ext_cancel_job(payload.jobId)


@app.get("/ext/fb/poll")
async def api_ext_fb_poll():
    job = reels_post_service.ext_poll()
    return {"job": job}


@app.get("/ext/fb/video/{filename}")
async def api_ext_fb_video(filename: str):
    out_dir = batch_service.get_output_dir().resolve()
    safe_name = Path(filename).name
    target = (out_dir / safe_name).resolve()
    if target.parent != out_dir or not target.exists() or target.suffix.lower() != ".mp4":
        raise HTTPException(status_code=404, detail="ไม่พบไฟล์วิดีโอ")
    return FileResponse(str(target), media_type="video/mp4")


@app.post("/ext/fb/result")
async def api_ext_fb_result(payload: ReelsExtResultRequest):
    return reels_post_service.ext_result(
        job_id=payload.jobId,
        ok=payload.ok,
        error=payload.error,
        post_url=payload.postUrl,
    )


@app.post("/api/reels/pages/toggle")
async def api_reels_toggle_page(payload: ReelsTogglePageRequest):
    pages = await asyncio.to_thread(reels_post_service.toggle_page, payload.pageId, payload.disabled)
    return {"status": "ok", "pages": pages}


@app.delete("/api/reels/pages/{page_id}")
async def api_reels_delete_page(page_id: str):
    pages = await asyncio.to_thread(reels_post_service.delete_page, page_id)
    return {"status": "ok", "pages": pages}


@app.post("/api/reels/settings")
async def api_reels_save_settings(payload: ReelsSettingsRequest):
    cfg = reels_post_service.load_reels_config()
    if payload.fbIntervalMinutes is not None:
        cfg["fbIntervalMinutes"] = max(0, min(1440, int(payload.fbIntervalMinutes)))
    if payload.fbAfterPost in ("trash", "delete"):
        cfg["fbAfterPost"] = payload.fbAfterPost
    if payload.autoAssignPages is not None:
        cfg["autoAssignPages"] = bool(payload.autoAssignPages)
    if payload.aiLabel is not None:
        cfg["aiLabel"] = bool(payload.aiLabel)
    if payload.captionPrompt is not None:
        cfg["captionPrompt"] = payload.captionPrompt.strip() or reels_post_service.DEFAULT_CAPTION_PROMPT
    reels_post_service.save_reels_config(cfg)
    auto_updated = 0
    if payload.autoAssignPages:
        auto_updated = await asyncio.to_thread(reels_post_service.auto_assign_library_clips)
    return {"status": "ok", "autoUpdated": auto_updated}


@app.post("/api/reels/reset-caption-prompt")
async def api_reels_reset_caption_prompt():
    cfg = reels_post_service.load_reels_config()
    cfg["captionPrompt"] = reels_post_service.DEFAULT_CAPTION_PROMPT
    reels_post_service.save_reels_config(cfg)
    return {"status": "ok", "captionPrompt": cfg["captionPrompt"]}


# Mount static frontend
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

"""
ComfyUI-OpenFolder — пункт «Открыть в Проводнике» в меню панели «Медиафайлы».

Бэкенд-часть: HTTP-эндпоинт POST /openfolder/action, который по имени файла
или id ассета/задачи находит файл в директориях input/output/temp/user
и открывает его папку в Проводнике Windows (с выделением файла).

Фронтенд-часть (web/open_folder.js) добавляет пункты меню
«Открыть в Проводнике» / «Копировать путь».
(Действие open_folder на бэкенде осталось, но из меню удалено как дублирующее.)
"""

import json
import os
import re
import subprocess
import sys
import time

from server import PromptServer

WEB_DIRECTORY = "./web"

# Пустые карты — узел в граф не добавляем, нужен только HTTP + web-часть
NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

_DEBUG_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug.log")


def _debug(msg):
    """Пишет каждый запрос/результат в debug.log рядом с расширением."""
    try:
        with open(_DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass

# Директории, внутри которых разрешено искать файлы
_base_dirs_cache = None


def _base_dirs():
    global _base_dirs_cache
    if _base_dirs_cache is not None:
        return _base_dirs_cache
    dirs = []
    try:
        import folder_paths

        for t in ("output", "input", "temp", "user"):
            try:
                d = folder_paths.get_directory_by_type(t)
                if d:
                    dirs.append(os.path.realpath(d))
            except Exception:
                pass
    except Exception:
        pass
    _base_dirs_cache = dirs
    return dirs


def _is_under(path, roots):
    p = os.path.realpath(path)
    return any(p == r or p.startswith(r + os.sep) for r in roots)


def _find_by_filename(filename, roots):
    """Ищет файл с данным именем рекурсивно в разрешённых корнях.

    При нескольких совпадениях выбирает самый свежий по mtime.
    """
    filename = os.path.basename(filename)  # защита от путей
    if not filename or filename in (".", ".."):
        return None
    best = None
    best_mtime = -1.0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if filename in filenames:
                candidate = os.path.join(dirpath, filename)
                try:
                    mtime = os.path.getmtime(candidate)
                except OSError:
                    continue
                if mtime > best_mtime:
                    best_mtime = mtime
                    best = candidate
    return best


def _find_by_direct(filename, subfolder, ftype, roots):
    """Точный путь: <type>/<subfolder>/<filename>, если файл там лежит."""
    if not filename or ".." in filename.split("/") or ".." in filename.split("\\"):
        return None
    for root in roots:
        base = os.path.basename(root)
        # type может быть 'output'/'input'/'temp'; корень уже может быть этим типом
        candidates = [root]
        if ftype and ftype != base:
            candidates.append(os.path.join(root, ftype))
        for c in candidates:
            target = os.path.join(c, subfolder or "", filename)
            target = os.path.normpath(target)
            if _is_under(target, roots) and os.path.isfile(target):
                return target
    return None


def _find_by_job_id(job_id, roots):
    """Job id -> история выполнений (ComfyUI 0.48: prompt_queue.get_history)."""
    try:
        server = PromptServer.instance
        history = server.prompt_queue.get_history(prompt_id=job_id) or {}
        entry = history.get(job_id)
        if entry:
            outputs = entry.get("outputs", {}) or {}
            best = None
            best_mtime = -1.0
            for node_out in outputs.values():
                for key in ("images", "gifs", "videos", "audio", "files"):
                    for item in node_out.get(key, []) or []:
                        fn = item.get("filename")
                        if not fn:
                            continue
                        path = _find_by_direct(
                            fn, item.get("subfolder", ""), item.get("type", ""), roots
                        ) or _find_by_filename(fn, roots)
                        if not path:
                            continue
                        try:
                            mtime = os.path.getmtime(path)
                        except OSError:
                            continue
                        if mtime > best_mtime:
                            best_mtime = mtime
                            best = path
            if best:
                return best
    except Exception as e:
        print(f"[ComfyUI-OpenFolder] history lookup failed: {e}")
    return None


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


_assets_list_cache = None  # (timestamp, items)


async def _assets_list(port):
    """Список ассетов /api/assets?limit=1000, кеш на 10 секунд."""
    global _assets_list_cache
    now = time.time()
    if _assets_list_cache and now - _assets_list_cache[0] < 10:
        return _assets_list_cache[1]
    import aiohttp

    try:
        # limit>200 сервер отвергает (400); список приходит от свежих к старым,
        # нужные записи всегда в первых 200
        url = f"http://127.0.0.1:{port}/api/assets?limit=200"
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
    except Exception as e:
        print(f"[ComfyUI-OpenFolder] assets list fetch failed: {e}")
        return []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items") or data.get("assets") or []
    else:
        items = []
    _assets_list_cache = (now, items)
    return items


async def _find_by_uuid_asset(asset_id, roots):
    """Uuid из панели «Медиафайлы» (режим --enable-assets).

    Сначала спрашиваем /api/assets/<id>. Если он отвечает 404 — id может
    быть job/prompt-идентификатором карточки (так отдаёт панель для свежих
    ассетов): тогда ищем запись в списке /api/assets по id/job_id/prompt_id
    и берём из неё готовый metadata.file_path или имя файла.
    """
    import aiohttp

    port = getattr(PromptServer.instance, "port", None) or 8188

    data = None
    try:
        url = f"http://127.0.0.1:{port}/api/assets/{asset_id}"
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
    except Exception as e:
        print(f"[ComfyUI-OpenFolder] assets api lookup failed: {e}")

    if data is None:
        for entry in await _assets_list(port):
            if not isinstance(entry, dict):
                continue
            if asset_id in (
                entry.get("id"),
                entry.get("job_id"),
                entry.get("prompt_id"),
            ):
                data = entry
                break

    if data is None:
        return None

    # в списке лежит готовый абсолютный путь — используем напрямую
    file_path = ((data.get("metadata") or {}).get("file_path") or "").strip()
    if file_path and _is_under(file_path, roots) and os.path.exists(file_path):
        return file_path

    job_id = (data.get("job_id") or data.get("prompt_id") or "").strip()
    if job_id:
        path = _find_by_job_id(job_id, roots)
        if path:
            return path

    for key in ("name", "loader_path"):
        name = (data.get(key) or "").strip()
        if name:
            path = _find_by_filename(name, roots)
            if path:
                return path
    return None


async def _find_by_asset_id(asset_id, roots):
    """Разрешает id из панели ассетов.

    Форматы id:
      - '<uuid>'                     — ассет из API /api/assets (Desktop);
      - 'input-<index>-<filepath>'   — входной файл (путь зашит в id);
      - '<prompt_id>' (job id)       — выход задачи, ищем в истории;
      - иначе считаем именем файла.
    """
    if _UUID_RE.match(asset_id):
        return await _find_by_uuid_asset(asset_id, roots)

    m = re.match(r"^input-\d+-(.+)$", asset_id)
    if m:
        rel = m.group(1)
        direct = _find_by_direct(
            os.path.basename(rel),
            os.path.dirname(rel).replace("\\", "/"),
            "input",
            roots,
        )
        return direct or _find_by_filename(rel, roots)

    path = _find_by_job_id(asset_id, roots)
    if path:
        return path

    # на всякий случай — как имя файла
    return _find_by_filename(asset_id, roots)


def _open_in_explorer(path, reveal=True):
    """Открывает файл (с выделением) или его папку в Проводнике."""
    target = path if reveal and os.path.isfile(path) else (
        path if os.path.isdir(path) else os.path.dirname(path)
    )
    if sys.platform == "win32":
        if reveal and os.path.isfile(path):
            subprocess.Popen(["explorer.exe", f"/select,{path}"])
        else:
            subprocess.Popen(["explorer.exe", target])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R" if reveal else "", target])
    else:
        subprocess.Popen(["xdg-open", target])


def _json_response(data, status=200):
    from aiohttp import web

    return web.json_response(data, status=status)


async def _resolve_path(filename, subfolder, ftype, asset_id):
    """Общее разрешение цели запроса в абсолютный путь (или None)."""
    roots = _base_dirs()
    if not roots:
        return None
    if filename:
        return _find_by_direct(filename, subfolder, ftype, roots) or _find_by_filename(
            filename, roots
        )
    if asset_id:
        return await _find_by_asset_id(asset_id, roots)
    return None


@PromptServer.instance.routes.post("/openfolder/action")
async def openfolder_action(request):
    try:
        data = await request.json()
    except Exception:
        return _json_response({"ok": False, "error": "invalid json"}, 400)

    action = data.get("action", "reveal")  # reveal | open_folder | copy
    filename = (data.get("filename") or "").strip()
    subfolder = (data.get("subfolder") or "").strip()
    ftype = (data.get("type") or "").strip()
    asset_id = (data.get("asset_id") or "").strip()

    _debug(f"action={action} filename={filename!r} subfolder={subfolder!r} "
           f"type={ftype!r} asset_id={asset_id!r}")

    path = await _resolve_path(filename, subfolder, ftype, asset_id)

    if not path or not os.path.exists(path):
        _debug(f"  -> 404 not found: {filename or asset_id}")
        return _json_response(
            {"ok": False, "error": f"file not found: {filename or asset_id}"}
        , 404)

    _debug(f"  -> resolved: {path}")

    if action == "copy":
        return _json_response({"ok": True, "path": path})

    try:
        _open_in_explorer(path, reveal=(action == "reveal"))
        _debug(f"  -> explorer launched for {path}")
    except Exception as e:
        _debug(f"  -> explorer launch FAILED: {e}")
        return _json_response({"ok": False, "error": str(e)}, 500)

    return _json_response({"ok": True, "path": path})


@PromptServer.instance.routes.get("/openfolder/content")
async def openfolder_content(request):
    """Отдаёт содержимое файла (для «Копировать файл в буфер обмена»)."""
    import mimetypes

    filename = (request.query.get("filename") or "").strip()
    subfolder = (request.query.get("subfolder") or "").strip()
    ftype = (request.query.get("type") or "").strip()
    asset_id = (request.query.get("asset_id") or "").strip()

    _debug(f"content filename={filename!r} subfolder={subfolder!r} "
           f"type={ftype!r} asset_id={asset_id!r}")

    path = await _resolve_path(filename, subfolder, ftype, asset_id)

    if not path or not os.path.isfile(path):
        return _json_response(
            {"ok": False, "error": f"file not found: {filename or asset_id}"}
        , 404)

    from aiohttp import web

    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return web.FileResponse(path, headers={"Content-Type": ctype})
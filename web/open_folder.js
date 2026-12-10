// ComfyUI-OpenFolder — frontend-часть.
//
// Добавляет в контекстное меню панели «Медиафайлы» (Assets / Media assets)
// три пункта:
//   - Открыть в Проводнике          (открывает папку и выделяет файл)
//   - Копировать путь               (абсолютный путь в буфер обмена)
//   - Копировать файл в буфер       (сам файл — для вставки в другие приложения)
//
// Работает через DOM-перехват: ловит contextmenu / клик по кнопке «ещё»
// на карточках ассетов, а когда фронтенд открывает своё меню (reka-ui,
// [role="menu"] в body) — дописывает свои пункты. Никаких внутренних
// API фронтенда не трогает, поэтому переживёт обновления UI.

(() => {
  const ENDPOINT = "/openfolder/action";
  const PENDING_TTL = 1500; // мс, в течение которых ждём появления меню

  let pending = null; // { assetId?, filename?, ts }

  // --- извлечение цели из DOM ------------------------------------------------

  const ASSET_LABEL_RE = [
    /^(.*) - .{1,40} asset$/, // en: "name.png - image asset"
    /^(.*) - ресурс типа .{1,40}$/, // ru: "name.png - ресурс типа изображение"
  ];

  const MORE_OPTIONS_RE = /^(more options|больше опций)$/i;

  function extractTarget(event) {
    const t = event.target;
    if (!t || typeof t.closest !== "function") return null;

    // Грид-вид: корень карточки несёт data-asset-id
    const card = t.closest("[data-asset-id]");
    if (card) {
      const id = card.getAttribute("data-asset-id");
      if (id) return { assetId: id };
    }

    // Список-вид: элемент с role=button и aria-label "<name> - <type> asset"
    const btn = t.closest('[role="button"][aria-label]');
    if (btn) {
      const label = btn.getAttribute("aria-label") || "";
      for (const re of ASSET_LABEL_RE) {
        const m = label.match(re);
        if (m && m[1]) return { filename: m[1] };
      }
    }
    return null;
  }

  function onContextMenu(event) {
    const target = extractTarget(event);
    if (target) pending = { ...target, ts: Date.now() };
  }

  function onClick(event) {
    const t = event.target;
    if (!t || typeof t.closest !== "function") return;
    const btn = t.closest("button[aria-label]");
    if (!btn) return;
    const label = (btn.getAttribute("aria-label") || "").trim();
    if (!MORE_OPTIONS_RE.test(label)) return;
    const target = extractTarget(event);
    if (target) pending = { ...target, ts: Date.now() };
  }

  // --- вставка пунктов в меню -------------------------------------------------

  const ITEM_CLASS =
    "flex min-h-8 cursor-pointer items-center gap-2 rounded-md px-3 py-1.5 text-sm outline-none hover:bg-accent";

  const FOLDER_SVG =
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/></svg>';
  const COPY_SVG =
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>';
  const COPY_FILE_SVG =
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><circle cx="11.5" cy="13.5" r="2.5"/><path d="M13.3 15.3 15 17"/></svg>';

  function makeItem(label, iconSvg, onClickFn) {
    const el = document.createElement("div");
    el.setAttribute("role", "menuitem");
    el.className = ITEM_CLASS;
    el.innerHTML = iconSvg + '<span class="min-w-0 flex-1"><span class="block truncate"></span></span>';
    el.querySelector("span span").textContent = label;
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      onClickFn();
    });
    return el;
  }

  function makeSeparator() {
    const el = document.createElement("div");
    el.setAttribute("role", "separator");
    el.className = "bg-border -mx-1 my-1 h-px";
    return el;
  }

  // Цель (assetId/filename) передаётся явно: она сохранена в самом меню при
  // инжекции. Раньше здесь читался глобальный `pending`, который наблюдатель
  // мутаций обнулял через PENDING_TTL — клик позже 1.5 с после правого клика
  // молча ничего не делал (баг 2026-12-10, вечер).
  function callAction(action, target) {
    if (!target) return;
    const { assetId, filename } = target;
    fetch(ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, asset_id: assetId, filename }),
    })
      .then((r) => r.json())
      .then((res) => {
        if (!res.ok) {
          console.warn("[ComfyUI-OpenFolder] сервер ответил ошибкой:", res);
          showToast(
            "OpenFolder: файл не найден на диске" +
              (res.error ? " (" + res.error + ")" : ""),
            true
          );
          return;
        }
        if (action === "copy" && res.path) {
          copyText(res.path);
          showToast("OpenFolder: путь скопирован в буфер обмена", false);
        }
      })
      .catch((err) => {
        console.warn("[ComfyUI-OpenFolder] ошибка запроса:", err);
        showToast("OpenFolder: сервер не ответил (" + err + ")", true);
      });
  }

  // --- уведомления -------------------------------------------------------------
  // Маленький собственный тост (без зависимостей от внутреннего API фронтенда):
  // показываем результат, чтобы «молчаливый» сбой больше не выглядел зависанием.

  function showToast(msg, isError) {
    try {
      let host = document.getElementById("of-toast-host");
      if (!host) {
        host = document.createElement("div");
        host.id = "of-toast-host";
        host.style.cssText =
          "position:fixed;right:16px;bottom:16px;z-index:100000;" +
          "display:flex;flex-direction:column;gap:8px;pointer-events:none;";
        document.body.appendChild(host);
      }
      const el = document.createElement("div");
      el.textContent = msg;
      el.style.cssText =
        "max-width:380px;padding:10px 14px;border-radius:8px;font-size:13px;" +
        "color:#fff;background:" + (isError ? "#8e2a2a" : "#2f3437") + ";" +
        "box-shadow:0 4px 12px rgba(0,0,0,.45);opacity:0;transition:opacity .2s;";
      host.appendChild(el);
      requestAnimationFrame(() => {
        el.style.opacity = "1";
      });
      setTimeout(() => {
        el.style.opacity = "0";
        setTimeout(() => el.remove(), 300);
      }, 4000);
    } catch (_) {
      /* тосты не должны ломать логику */
    }
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
    } else {
      fallbackCopy(text);
    }
  }

  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
    } catch (_) {
      /* ignore */
    }
    document.body.removeChild(ta);
  }

  // Копирует сам файл в буфер обмена (для вставки в другие приложения).
  // Файл забирается с нашего бэкенда и кладётся через ClipboardItem.
  function copyFileAction(target) {
    if (!target) return;

    const params = new URLSearchParams();
    if (target.assetId) params.set("asset_id", target.assetId);
    else if (target.filename) params.set("filename", target.filename);

    fetch("/openfolder/content?" + params.toString())
      .then((r) => {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.blob();
      })
      .then((blob) => {
        if (!window.ClipboardItem || !navigator.clipboard?.write) {
          throw new Error("ClipboardItem не поддерживается");
        }
        const mime = blob.type || "application/octet-stream";
        return navigator.clipboard.write([new ClipboardItem({ [mime]: blob })]);
      })
      .then(() => showToast("OpenFolder: файл скопирован в буфер обмена", false))
      .catch((err) => {
        console.warn("[ComfyUI-OpenFolder] не удалось скопировать файл:", err);
        showToast("OpenFolder: не удалось скопировать файл (" + err + ")", true);
      });
  }

  function closeMenu(menuEl) {
    // reka-ui закрывается по Escape на элементе контента
    menuEl.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true })
    );
  }

  function injectIntoMenu(menuEl, target) {
    // Цель храним в самом элементе меню: переживает любые задержки и
    // обновляется при каждом открытии (reka-ui может переиспользовать элемент).
    if (target) menuEl._ofTarget = target;
    if (menuEl.dataset.ofInjected) return;
    menuEl.dataset.ofInjected = "1";

    menuEl.appendChild(makeSeparator());
    // «Открыть в Проводнике» и так выделяет файл в его папке — отдельный
    // пункт «Открыть папку» не нужен (решение пользователя, 2026-12-10).
    menuEl.appendChild(
      makeItem("Открыть в Проводнике", FOLDER_SVG, () => {
        callAction("reveal", menuEl._ofTarget);
        closeMenu(menuEl);
      })
    );
    menuEl.appendChild(
      makeItem("Копировать путь", COPY_SVG, () => {
        callAction("copy", menuEl._ofTarget);
        closeMenu(menuEl);
      })
    );
    menuEl.appendChild(
      makeItem("Копировать файл в буфер обмена", COPY_FILE_SVG, () => {
        copyFileAction(menuEl._ofTarget);
        closeMenu(menuEl);
      })
    );
  }

  const observer = new MutationObserver((mutations) => {
    if (!pending) return;
    if (Date.now() - pending.ts > PENDING_TTL) {
      pending = null;
      return;
    }
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (!(node instanceof HTMLElement)) continue;
        const menus =
          node.matches?.('[role="menu"]')
            ? [node]
            : Array.from(node.querySelectorAll?.('[role="menu"]') || []);
        for (const menu of menus) {
          // инъектим только меню, открывшееся после нашего правого клика;
          // цель кладём в элемент меню, чтобы клик работал в любой момент
          injectIntoMenu(menu, { ...pending });
        }
      }
    }
  });

  function init() {
    document.addEventListener("contextmenu", onContextMenu, true);
    document.addEventListener("click", onClick, true);
    observer.observe(document.body, { childList: true, subtree: true });
    console.info("[ComfyUI-OpenFolder] расширение загружено");
  }

  if (document.body) init();
  else document.addEventListener("DOMContentLoaded", init);
})();
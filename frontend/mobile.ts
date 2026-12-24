// Keep QQ's React views mounted so switching panels preserves the chat and virtual queue.
export function mountPhoneControls(frame: HTMLIFrameElement) {
  const media = matchMedia("(max-width: 720px)");
  const line = "M3 5h18M3 12h18M3 19h10M17 16l4 3-4 3z";
  const bubble = "M5 3h14a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-7l-5 4v-4H5a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3Z";
  function button(id: string, name: string, path: string) {
    const el = document.createElement("button");
    el.id = id;
    el.className = "mb-phone";
    el.type = "button";
    el.setAttribute("aria-label", name);
    el.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" width="24" height="24" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" fill="none" stroke-width="1.7"><path d="${path}"/></svg>`;
    document.body.append(el);
    return el;
  }

  const queue = button("mb-queue", "播放列表", line);
  const chat = button("mb-chat", "打开聊天", bubble);
  const close = button("mb-close", "收起列表", "M5 9l7 7 7-7");
  const dim = document.createElement("div");
  dim.id = "mb-dim";
  dim.className = "mb-phone";
  document.body.append(dim);
  function panel(name: "player" | "queue" | "chat") {
    document.body.dataset.panel = name;
    chat.setAttribute("aria-expanded", String(name === "chat"));
    chat.setAttribute("aria-label", name === "chat" ? "收起聊天" : "打开聊天");
    queue.setAttribute("aria-expanded", String(name === "queue"));
    if (name === "queue") close.focus();
    frame.contentWindow?.postMessage({panel: name}, "*");
  }

  function dismiss() {
    const last = document.body.dataset.panel;
    panel("player");
    if (media.matches) (last === "queue" ? queue : chat).focus();
  }
  queue.onclick = () => { panel("queue"); };
  chat.onclick = () => { panel(document.body.dataset.panel === "chat" ? "player" : "chat"); };
  dim.onclick = close.onclick = dismiss;
  window.addEventListener("message", (event: MessageEvent<unknown>) => {
    if (event.source !== frame.contentWindow || event.origin !== "null") return;
    if (event.data === "mb:players:open") document.body.dataset.playerSheet = "true";
    if (event.data === "mb:players:closed") delete document.body.dataset.playerSheet;
    if (event.data === "mb:chat") panel("chat");
    if (event.data === "mb:player") panel("player");
    if (event.data === "mb:role") document.body.dataset.role = "true";
    if (event.data === "mb:classic") delete document.body.dataset.role;
  });
  document.addEventListener("keydown", (event) => {
    if (media.matches && event.key === "Escape" && document.body.dataset.panel !== "player") dismiss();
  });
  media.addEventListener("change", () => { panel("player"); });
  frame.addEventListener("load", () => { delete document.body.dataset.playerSheet; panel("player"); });
  panel("player");
}

export function bindPhoneView() {
  const phone = matchMedia("(max-width: 720px)");
  const origin = "null";
  const show = (view: "chat" | "player") => { window.parent.postMessage("mb:" + view, "*"); };
  window.addEventListener("message", (event: MessageEvent<unknown>) => {
    const maOrigin = document.querySelector<HTMLMetaElement>('meta[name="ma-origin"]')?.content;
    if (event.source !== window.parent || (event.origin !== origin && event.origin !== maOrigin)) return;
    if (!event.data || typeof event.data !== "object" || !("panel" in event.data)) return;
    const name = event.data.panel;
    if (name !== "queue" && name !== "player" && name !== "chat") return;
    document.body.dataset.panel = name;
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  });
  let start: Touch | undefined;
  document.addEventListener("touchstart", (event) => {
    start = undefined;
    if (!phone.matches || event.touches.length !== 1 || !(event.target instanceof Element)) return;
    if (event.target.closest("input,dialog,#mb-player-selector,.ai_radio_settings_popover,.ai_radio_location_card,.ai_radio_companion_role_dialog,.ai_radio_play_progress")) return;
    start = event.touches[0];
  }, {passive: true});
  document.addEventListener("touchend", (event) => {
    const end = event.changedTouches[0];
    if (!start || !end) return;
    const dx = end.clientX - start.clientX;
    const dy = end.clientY - start.clientY;
    start = undefined;
    if (document.body.dataset.panel === "queue") {
      const list = document.querySelector(".ai_radio_queue_list");
      if (dy > 56 && !list?.scrollTop) show("player");
    } else if (Math.abs(dx) > Math.max(48, Math.abs(dy) * 1.5)) {
      show(dx < 0 ? "chat" : "player");
    }
  }, {passive: true});
  document.addEventListener("keydown", (event) => {
    if (phone.matches && event.key === "Escape") show("player");
  });
}

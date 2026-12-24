import type {PlayerChoice} from "./api";

type Choices = {players: PlayerChoice[]; selectedPlayer: string | null};
const speaker = '<svg viewBox="0 0 24 24" aria-hidden="true" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="5" y="2" width="14" height="20" rx="3"/><circle cx="12" cy="14" r="4"/><path d="M10 6h4"/></svg>';

export function playerPicker(state: Choices, select: (id: string) => Promise<void>) {
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.id = "mb-player-selector";
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.innerHTML = speaker + '<span></span><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor"><path d="m4 6 4 4 4-4"/></svg>';
  const label = trigger.querySelector("span");
  const sheet = document.createElement("dialog");
  sheet.id = "mb-players";
  sheet.setAttribute("aria-labelledby", "mb-players-title");
  sheet.innerHTML = '<header><div><h2 id="mb-players-title">选择播放器</h2><p>控制哪个房间的音乐</p></div><button type="button" aria-label="关闭播放器选择">×</button></header><div class="mb-player-options" role="radiogroup" aria-label="MA 播放器"></div><p role="status" aria-live="polite"></p>';
  document.body.append(sheet);
  const list = sheet.querySelector(".mb-player-options");
  const notice = sheet.querySelector('[role="status"]');
  const close = sheet.querySelector("header button");
  let busy = false;
  let rendered = "";
  const phone = matchMedia("(max-width: 720px)");
  let currentRoot: HTMLElement | undefined;
  function mount(root: HTMLElement) {
    currentRoot = root;
    const target = phone.matches ? document.body : root.querySelector(".ai_radio_player .ai_radio_track, .ai_radio_companion_player, .ai_radio_controls");
    if (target && trigger.parentElement !== target) target.append(trigger);
  }
  phone.addEventListener("change", () => { if (currentRoot) mount(currentRoot); });

  function refresh() {
    const chosen = state.players.find((player) => player.id === state.selectedPlayer);
    const name = chosen?.name ?? "选择播放器";
    if (label) label.textContent = name;
    trigger.title = name;
    trigger.setAttribute("aria-label", "切换播放器，当前：" + name);
    const value = JSON.stringify([state.players, state.selectedPlayer]);
    if (value === rendered) return;
    rendered = value;
    list?.replaceChildren();
    for (const player of state.players) {
      const option = document.createElement("button");
      option.type = "button";
      option.className = "mb-player-option";
      option.setAttribute("role", "radio");
      option.setAttribute("aria-checked", String(player.id === state.selectedPlayer));
      option.disabled = !player.available;
      option.innerHTML = speaker + '<span class="mb-player-copy"><strong></strong><small></small></span><span class="mb-player-check" aria-hidden="true">✓</span>';
      const title = option.querySelector("strong");
      const detail = option.querySelector("small");
      if (title) title.textContent = player.name;
      if (detail) detail.textContent = !player.available ? "暂不可用" : player.playing ? "正在播放" : "可播放";
      option.onclick = async () => {
        if (busy) return;
        busy = true;
        trigger.disabled = true;
        if (notice) notice.textContent = "正在切换…";
        try {
          await select(player.id);
          refresh();
          sheet.close();
          trigger.focus();
        } catch (error) {
          if (notice) notice.textContent = error instanceof Error ? error.message : "切换失败，请重试。";
        } finally {
          busy = false;
          trigger.disabled = false;
        }
      };
      list?.append(option);
    }
    if (notice && !state.players.length) notice.textContent = "MA 还没有你可以控制的播放器。";
  }

  trigger.onclick = () => {
    refresh();
    if (notice && state.players.length) notice.textContent = "";
    if (!sheet.open) {
      sheet.showModal();
      window.parent.postMessage("mb:players:open", "*");
    }
  };
  if (close instanceof HTMLButtonElement) close.onclick = () => { sheet.close(); };
  sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.close(); });
  sheet.addEventListener("close", () => {
    window.parent.postMessage("mb:players:closed", "*");
    trigger.focus();
  });
  refresh();
  return {
    refresh,
    mount,
  };
}

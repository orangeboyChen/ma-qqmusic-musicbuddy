import {api, type Option, type Song} from "./api";

function element<T extends HTMLElement>(id: string, type: new () => T): T {
  const result = document.getElementById(id);
  if (!(result instanceof type)) {
    throw new Error(`Missing page element: ${id}`);
  }
  return result;
}

function displayError(error: unknown): string {
  return error instanceof Error ? error.message : "暂时无法连接音乐搭子。";
}

const chat = element("chat-form", HTMLFormElement);
const message = element("message", HTMLInputElement);
const messages = element("messages", HTMLOListElement);
const send = element("send", HTMLButtonElement);
const reset = element("reset", HTMLButtonElement);
const account = element("account", HTMLSelectElement);
const voice = element("voice", HTMLSelectElement);
const player = element("player", HTMLSelectElement);
const queue = element("queue", HTMLButtonElement);
const status = element("status", HTMLParagraphElement);
const recommendations = element("recommendations", HTMLElement);
const songs = element("songs", HTMLOListElement);
let turn: string | null = null;
let busy = false;

function updateControls() {
  send.disabled = busy || !account.value;
  reset.disabled = busy || !account.value;
  queue.disabled = busy || !turn || !player.value;
  account.disabled = busy;
  voice.disabled = busy;
  player.disabled = busy;
}

function addMessage(who: "user" | "assistant", content: string) {
  const entry = document.createElement("li");
  const speaker = document.createElement("span");
  const text = document.createElement("p");
  entry.className = who;
  speaker.className = "speaker";
  speaker.textContent = who === "user" ? "你" : "音乐搭子";
  text.className = "message";
  text.textContent = content;
  entry.append(speaker, text);
  messages.append(entry);
  messages.scrollTop = messages.scrollHeight;
}

function showSongs(items: Song[]) {
  songs.replaceChildren(
    ...items.map((song) => {
      const item = document.createElement("li");
      item.textContent = song.title || String(song.id);
      return item;
    }),
  );
  recommendations.hidden = items.length === 0;
}

function addOptions(select: HTMLSelectElement, entries: Option[]) {
  for (const entry of entries) {
    select.add(new window.Option(entry.name, entry.id));
  }
}

async function sendChat() {
  const text = message.value.trim();
  if (busy || !text) return;
  busy = true;
  updateControls();
  status.textContent = "等音乐搭子回复…";
  try {
    const data = await api.chat(text, account.value);
    addMessage("user", text);
    if (data.reply) addMessage("assistant", data.reply);
    showSongs(data.songs);
    turn = data.songs.length ? data.turn : null;
    message.value = "";
    status.textContent = data.reply || data.songs.length ? "" : "这条消息没有返回文字或推荐。";
  } catch (error) {
    status.textContent = displayError(error);
  } finally {
    busy = false;
    updateControls();
    message.focus();
  }
}

async function clearConversation() {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    await api.reset();
    messages.replaceChildren();
    turn = null;
    showSongs([]);
    status.textContent = "";
    message.focus();
  } catch (error) {
    status.textContent = displayError(error);
  } finally {
    busy = false;
    updateControls();
  }
}

async function enqueue() {
  if (busy || !turn) return;
  busy = true;
  updateControls();
  status.textContent = "正在加入播放队列…";
  try {
    const result = await api.enqueue(turn, player.value, voice.value || null);
    turn = null;
    const skipped = result.skipped_songs.length;
    const missing = result.songs_without_narration.length;
    status.textContent =
      `已加入 ${String(result.tracks)} 首歌和 ${String(result.clips)} 段原版播报。` +
      (skipped ? ` ${String(skipped)} 首歌无法加入。` : "") +
      (missing ? ` ${String(missing)} 首歌没有可用播报。` : "");
  } catch (error) {
    status.textContent = displayError(error);
  } finally {
    busy = false;
    updateControls();
  }
}

async function load() {
  try {
    const data = await api.load();
    addOptions(account, data.accounts);
    element("account-field", HTMLDivElement).hidden = data.accounts.length < 2;
    addOptions(voice, [{id: "", name: "关闭语音播报"}, ...data.voices]);
    if (data.voices.length) voice.selectedIndex = 1;
    element("voice-hint", HTMLParagraphElement).hidden = data.voices.length > 0;
    addOptions(player, data.players);
    status.textContent = data.accounts.length ? "" : "先在 Music Assistant 中连接 QQ Music 音乐源。";
  } catch (error) {
    status.textContent = displayError(error);
  }
  updateControls();
}

chat.addEventListener("submit", (event) => {
  event.preventDefault();
  void sendChat();
});
reset.addEventListener("click", () => { void clearConversation(); });
account.addEventListener("change", () => { void clearConversation(); });
player.addEventListener("change", updateControls);
queue.addEventListener("click", () => { void enqueue(); });

void load();

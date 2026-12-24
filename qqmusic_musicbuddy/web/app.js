"use strict";

const chat = document.querySelector("#chat-form");
const message = document.querySelector("#message");
const messages = document.querySelector("#messages");
const send = document.querySelector("#send");
const reset = document.querySelector("#reset");
const account = document.querySelector("#account");
const voice = document.querySelector("#voice");
const player = document.querySelector("#player");
const queue = document.querySelector("#queue");
const status = document.querySelector("#status");
const recommendations = document.querySelector("#recommendations");
const songs = document.querySelector("#songs");
let turn = null;
let busy = false;

async function api(path, body) {
  const response = await fetch("./" + path, body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "页面会话可能已过期，请从 MA 重新打开音乐搭子。");
  }
  return data;
}

function updateControls() {
  send.disabled = busy || !account.value;
  reset.disabled = busy || !account.value;
  queue.disabled = busy || !turn || !player.value;
  account.disabled = busy;
  voice.disabled = busy;
  player.disabled = busy;
}

function addMessage(who, content) {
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

function showSongs(items) {
  songs.replaceChildren(...items.map((song) => {
    const item = document.createElement("li");
    item.textContent = song.title || String(song.id);
    return item;
  }));
  recommendations.hidden = items.length === 0;
}

function addOptions(select, entries) {
  for (const entry of entries) {
    select.add(new Option(entry.name, entry.id));
  }
}

chat.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = message.value.trim();
  if (busy || !text) return;
  busy = true;
  updateControls();
  status.textContent = "等音乐搭子回复…";
  try {
    const data = await api("chat", {message: text, account_id: account.value});
    addMessage("user", text);
    if (data.reply) addMessage("assistant", data.reply);
    showSongs(data.songs);
    turn = data.songs.length ? data.turn : null;
    message.value = "";
    status.textContent = data.reply || data.songs.length ? "" : "这条消息没有返回文字或推荐。";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy = false;
    updateControls();
    message.focus();
  }
});

async function clearConversation() {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    await api("reset", {});
    messages.replaceChildren();
    turn = null;
    showSongs([]);
    status.textContent = "";
    message.focus();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy = false;
    updateControls();
  }
}

reset.addEventListener("click", clearConversation);
account.addEventListener("change", clearConversation);
player.addEventListener("change", updateControls);
queue.addEventListener("click", async () => {
  if (busy || !turn) return;
  busy = true;
  updateControls();
  status.textContent = "正在加入播放队列…";
  try {
    const result = await api("queue", {
      turn,
      queue_id: player.value,
      timbre: voice.value || null,
    });
    turn = null;
    const skipped = result.skipped_songs.length;
    const missing = result.songs_without_narration.length;
    status.textContent = `已加入 ${result.tracks} 首歌和 ${result.clips} 段原版播报。` +
      (skipped ? ` ${skipped} 首歌无法加入。` : "") +
      (missing ? ` ${missing} 首歌没有可用播报。` : "");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    busy = false;
    updateControls();
  }
});

async function load() {
  try {
    const data = await api("state");
    addOptions(account, data.accounts);
    document.querySelector("#account-field").hidden = data.accounts.length < 2;
    addOptions(voice, [{id: "", name: "关闭语音播报"}, ...data.voices]);
    if (data.voices.length) voice.selectedIndex = 1;
    document.querySelector("#voice-hint").hidden = data.voices.length > 0;
    addOptions(player, data.players);
    status.textContent = data.accounts.length
      ? ""
      : "先在 Music Assistant 中连接 QQ Music 音乐源。";
  } catch (error) {
    status.textContent = error.message;
  }
  updateControls();
}

load();

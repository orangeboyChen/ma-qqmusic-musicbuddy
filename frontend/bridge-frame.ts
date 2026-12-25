// Adapter for QQ's pinned public MusicBuddy webpack release.
import {bindChatAvailability} from "./chat";
import {playerPicker} from "./players";
import {bindPhoneView} from "./mobile";
import type {PlayerChoice, PlayerSnapshot, ReplyPoll, Weather} from "./api";

type FrameState = {dialogRevision: string; scene: string; weatherCity: string; players: PlayerChoice[]; selectedPlayer: string | null; accountKey: string; enabled: boolean; queue: PlayerSnapshot; selectedVoice: string | null};
type Reply = {thinking_ms?: number; answer_ms?: number; queue?: PlayerSnapshot; turn: string; reply: string; progress?: string[]; songs: Array<{id: number; title: string; type?: number}>};
type FrameCommand = {action: "player"; queueId: string} | {action: "state" | "history" | "timbres"} | {action: "chat"; text: string; newSession: boolean; scene: string; intent: string; clientKey: string} |
  {action: "scene"; scene: string} | {action: "poll"; turn: string; cursor: number} | {action: "abort"; turn: string} |
  {action: "now-playing"} |
  {action: "favorites"; songs: Array<{id: number; type: number}>; favorite?: boolean} |
  {action: "enable"; enabled: boolean} | {action: "hints"; turn: string} |
  {action: "voice"; voice: string | null} | {action: "weather"; city: string} |
  {action: "transport"; item: string | null; seek: number | null; songId?: number; title?: string; songType?: number} |
  {action: "companion"; operation: "config" | "songs" | "story"; cursor: string};
type ServiceCall = {module: string; method: string; param?: Record<string, unknown>};
type NativeCall = {cmd: string; params?: Record<string, unknown>; callback?: (data: object) => void};
type StateListener = (data: object) => void;
type NativeEvents = {onAIRadioUpdate: (listener: StateListener) => void; offAIRadioUpdate: (listener: StateListener) => void};
type ModuleFactory = (module: unknown, exports: Record<string, unknown>, require: WebpackRequire) => void;
type Chunk = [Array<number | string>, Record<string, ModuleFactory>, string[][]?];
type WebpackRequire = ((id: number) => {default: unknown}) & {e: (id: number) => Promise<void>; p: string};
type QQWindow = Window & {
  webpackJsonp: Chunk[];
  React: {createElement: (component: unknown) => unknown};
  ReactDOM: {createRoot: (element: HTMLElement) => {render: (element: unknown) => void}};
  SPD: {init: () => void; timing: Record<string, number>};
  __renderMode__: number;
  __ssrFirstPageData__: string;
  __musicbuddyScene: string;
};

const qq = window as unknown as QQWindow;
function coverUrl(path: string): string {
  if (!path.startsWith("/imageproxy/")) return "";
  const origin = document.querySelector<HTMLMetaElement>('meta[name="ma-origin"]')?.content;
  return origin ? new URL(path, origin).href : "";
}
const assistant = "music.aiAssistant.AiAssistantCtrlCenter";
const companionModule = "music.modio.ModioCompanion";
const entryId = "ma-musicbuddy-bridge";
const maQueueSongType = -1;

function isolatedStorage(weatherCity: string): Pick<Storage, "getItem" | "setItem" | "removeItem" | "clear" | "length" | "key"> {
  const items = new Map<string, string>();
  if (weatherCity || document.querySelector('meta[name="mb-location-approved"]')) {
    items.set("ai_radio_weather_authorized", "1");
  }
  return {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => { items.set(key, value); },
    removeItem: (key) => { items.delete(key); },
    clear: () => { items.clear(); },
    key: (index) => [...items.keys()][index] ?? null,
    get length() { return items.size; },
  };
}

function connect(): Promise<MessagePort> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      window.removeEventListener("message", receive);
      reject(new Error("请从 Music Assistant 的插件页打开原版界面。"));
    }, 5000);
    function receive(event: MessageEvent<unknown>) {
      const port = event.ports[0];
      const maOrigin = document.querySelector<HTMLMetaElement>('meta[name="ma-origin"]')?.content;
      if (event.source !== window.parent || (event.origin !== "null" && event.origin !== maOrigin) ||
          event.data !== "musicbuddy:connect" || !port) return;
      window.clearTimeout(timer);
      window.removeEventListener("message", receive);
      resolve(port);
    }
    window.addEventListener("message", receive);
    window.parent.postMessage("musicbuddy:ready", "*");
  });
}

function client(port: MessagePort) {
  type Pending = {resolve: (value: unknown) => void; reject: (error: Error) => void; timer: number};
  type Response = {id: number; value?: unknown; error?: string};
  const pending = new Map<number, Pending>();
  let sequence = 0;
  port.onmessage = ({data}: MessageEvent<Response>) => {
    const request = pending.get(data.id);
    if (!request) return;
    pending.delete(data.id);
    window.clearTimeout(request.timer);
    if (data.error) request.reject(new Error(data.error));
    else request.resolve(data.value);
  };
  return <T>(command: FrameCommand) => new Promise<T>((resolve, reject) => {
    const id = ++sequence;
    const timer = window.setTimeout(() => {
      pending.delete(id);
      reject(new Error("Music Assistant 等待响应超时。"));
    }, command.action === "chat" ? 90000 : 40000);
    pending.set(id, {resolve: (value) => { resolve(value as T); }, reject, timer});
    port.postMessage({...command, id});
  });
}

function chatContext(hint: unknown, fallback: string) {
  if (typeof hint === "string" && hint) {
    try {
      const value: unknown = JSON.parse(hint);
      if (value && typeof value === "object") {
        return {
          scene: "scene_mode" in value && typeof value.scene_mode === "string" ? value.scene_mode : fallback,
          intent: "intent" in value && typeof value.intent === "string" ? value.intent : "",
        };
      }
    } catch { /* QQ also supplies plain hints. */ }
  }
  return {scene: fallback, intent: ""};
}

function adapters(send: ReturnType<typeof client>, state: FrameState) {
  const favorites = new Map<string, boolean>();
  let favoriteRead: Promise<void> | undefined;
  let favoriteSampled = 0;
  let favoriteRetry = 0;
  const favoriteKey = (id: number, type: number) => String(type) + ":" + String(id);
  function queryFavorites(songs: Array<{id: number; type: number}>, callback: (value: object) => void) {
    void send<{state: boolean[]}>({action: "favorites", songs}).then((data) => {
      songs.forEach((song, index) => { if (typeof data.state[index] === "boolean") favorites.set(favoriteKey(song.id, song.type), data.state[index]); });
      callback({code: 0, data});
    }).catch(() => { callback({code: -1}); });
  }
  function refreshFavorites(force = false): Promise<void> {
    if (favoriteRead) return force ? favoriteRead.then(() => refreshFavorites(true)) : favoriteRead;
    const songs = state.queue.tracks.map(({id}) => ({id, type: maQueueSongType}));
    if (!songs.length || (!force && (performance.now() < favoriteRetry ||
        (performance.now() - favoriteSampled < 120000 &&
        songs.every(({id, type}) => favorites.has(favoriteKey(id, type))))))) return Promise.resolve();
    favoriteRead = (async () => {
      for (let offset = 0; offset < songs.length; offset += 100) {
        const batch = songs.slice(offset, offset + 100);
        const data = await send<{state: boolean[]}>({action: "favorites", songs: batch});
        batch.forEach(({id, type}, index) => { favorites.set(favoriteKey(id, type), data.state[index] === true); });
      }
      favoriteSampled = performance.now();
      for (const listener of listeners) listener(playerState());
    })().catch(() => { favoriteRetry = performance.now() + 30000; })
      .finally(() => { favoriteRead = undefined; });
    return favoriteRead;
  }
  let scene = state.scene === "default" ? "" : state.scene;
  let sceneWrite = Promise.resolve();
  let viewSession = "ma-musicbuddy";
  // Rebuild only the title-to-ID bindings the QQ view needs. Never pass along
  // stream URLs, deep links, tracking data or the full upstream message.
  function dialogText(text: string, songs: Reply["songs"] = [], stages: string[] = []) {
    if (stages.length && !/<agent[-\u2010-\u2015\u2212]step/u.test(text)) {
      const steps = stages.join("\n").replaceAll("<", "＜").replaceAll(">", "＞");
      text = "<agent-step>" + steps + "</agent-step><agent-text>" + text + "</agent-text>";
    }
    if (!songs.length || !text.includes("《")) return text;
    const items = songs.map(({id, title, type = 0}) => {
      return {itemId: id, mainText: title, songData: {id, type}};
    });
    const bytes = new TextEncoder().encode(JSON.stringify({type: 0, items}));
    return text + '<music-content data="' + btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join("")) + '"/>';
  }
  let revision = 0;
  let sampled = performance.now();
  function adopt(queue: PlayerSnapshot) {
    state.queue = queue;
    sampled = performance.now();
    revision++;
  }
  function progress() {
    const {current_id, tracks, elapsed, playing} = state.queue;
    const totalDuration = (tracks.find((track) => track.id === current_id)?.duration ?? 0) * 1000;
    const now = 1000 * elapsed + (playing ? performance.now() - sampled : 0);
    return {currentTime: Math.round(Math.min(totalDuration, now)), totalDuration};
  }
  async function service({module, method, param = {}}: ServiceCall) {
    if (module === assistant && method === "GetSessionHistory") {
      const history = await send<Array<{text: string; msgType: number; progress?: string[]; songs?: Reply["songs"]}>>({action: "history"});
      const msgList = history.map(({songs, progress, ...message}) => ({
        ...message, text: message.msgType === 2 ? dialogText(message.text, songs, progress) : message.text,
      }));
      if (!state.enabled && !msgList.length) document.body.dataset.empty = "true";
      return {code: 0, data: {retCode: 0, msgList}};
    }
    if (module === assistant && method === "AbortMessage" && typeof param.msgID === "string") {
      await send({action: "abort", turn: param.msgID}).catch(() => {});
      return {code: 0, data: {retCode: 0}};
    }
    if (module === assistant && method === "PollMessageChunk" && typeof param.msgID === "string") {
      try {
        const requestedAt = performance.now();
        const data = await send<ReplyPoll>({action: "poll", turn: param.msgID,
          cursor: typeof param.lastChunkIdx === "number" ? param.lastChunkIdx : 0});
        if (!data.chunks.length) await new Promise((resolve) => window.setTimeout(resolve,
          Math.max(0, 500 - (performance.now() - requestedAt))));
        if (data.result?.queue) {
          adopt(data.result.queue);
          for (const callback of listeners) callback(playerState());
        }
        const respMsg = data.chunks.map(({songs, progress: stages, ...chunk}) => ({
          ...chunk, text: dialogText(chunk.text, songs, stages),
        }));
        return {code: 0, data: {retCode: respMsg.length ? 1 : 0, respMsg}};
      } catch (error) {
        return {code: -1, msg: error instanceof Error ? error.message : "回复读取失败。"};
      }
    }
    if (module === assistant && method === "AiAssist" && typeof param.userMsgText === "string") {
      try {
        const context = chatContext(param.hintPayload, scene);
        if (context.intent === "proactive" || param.userMsgText.trim() === "轮询请求") {
          throw new Error("No background message");
        }
        if (!state.enabled) return {code: -1, msg: "请先打开右上角的音乐搭子。"};
        await sceneWrite;
        const result = await send<{turn: string; started_ms: number}>({
          action: "chat", text: param.userMsgText, newSession: !param.sessionID,
          clientKey: typeof param.userMsgClientKey === "string" ? param.userMsgClientKey : "",
          ...context,
        });
        if (!param.sessionID) viewSession = "ma-musicbuddy-" + result.turn;
        return {code: 0, data: {retCode: 0, sessionID: viewSession,
          userMsgID: param.userMsgClientKey,
          respMsg: {text: "", msgId: result.turn, chunkIdx: 0, isLastChunk: 0,
            msgTimestampMs: result.started_ms}}};
      } catch (error) {
        return {code: -1, msg: error instanceof Error ? error.message : "音乐搭子暂时没有回应。"};
      }
    }
    if (module === assistant && method === "GetHint" && typeof param.lastAiMsgID === "string") {
      const hintList = await send({action: "hints", turn: param.lastAiMsgID}).catch(() => []);
      return {code: 0, data: {retCode: 0, hintList}};
    }
    if (module === "music.modio.ModioWeather" && method === "GetWeather" && typeof param.CityName === "string") {
      try {
        const data = await send<Weather>({action: "weather", city: param.CityName});
        return {code: 0, data};
      } catch (error) {
        return {code: -1, msg: error instanceof Error ? error.message : "天气请求失败。"};
      }
    }
    if (module === "music.modio.ModioTTS" && method === "GetTimbreList") {
      const timbres = await send({action: "timbres"}).catch(() => []);
      return {code: 0, data: {timbres}};
    }
    if (module === companionModule) {
      if (method === "GetCompanionConfig") {
        return {code: 0, data: {skins: [], scenes: [], skinLevels: []}};
      }
      const operation = method === "GetCompanionSongHistory" ? "songs" :
        method === "GetCompanionStory" ? "story" : undefined;
      if (operation) {
        try {
          const data = await send<Record<string, unknown>>({
            action: "companion", operation, cursor: typeof param.cursor === "string" ? param.cursor : "",
          });
          return {code: 0, data};
        } catch (error) {
          return {code: -1, msg: error instanceof Error ? error.message : "陪伴内容暂不可用。"};
        }
      }
    }
    if (module === "tme_di.abtest.MusicABTest" && method === "get_strategy" && param.businessId === 10) {
      return {code: 0, data: {m_strategy: {AIDJvoice: {params: {voice_id: state.selectedVoice ?? ""}}}}};
    }
    return {code: -1, msg: "此操作尚未接入 Music Assistant。"};
  }

  class Service {
    request(input: ServiceCall | ServiceCall[]) {
      return Promise.all((Array.isArray(input) ? input : [input]).map(service));
    }
  }

  function playerState() {
    const {tracks, current_id, playing} = state.queue;
    const index = tracks.findIndex((track) => track.id === current_id);
    document.body.style.setProperty("--mb-artist", JSON.stringify(tracks[index]?.artist ?? ""));
    document.body.style.setProperty("--mb-title", JSON.stringify(tracks[index]?.title ?? ""));
    const cover = tracks[index]?.cover;
    const currentCover = coverUrl(cover ?? "");
    document.body.style.setProperty("--current-cover", currentCover ? `url(${JSON.stringify(currentCover)})` : "none");
    const songList = tracks.map((track) => ({
      id: track.id, name: track.title, singer: track.artist,
      imgUrl: coverUrl(track.cover), type: maQueueSongType,
      ...(favorites.has(favoriteKey(track.id, maQueueSongType)) ? {favorite: favorites.get(favoriteKey(track.id, maQueueSongType)), liked: favorites.get(favoriteKey(track.id, maQueueSongType))} : {}),
    }));
    return {
      cmd: 3, songList, description: state.queue.description ?? "", status: playing ? 1 : 0, currentSongInfo: songList[index],
      favorite: favorites.get(favoriteKey(current_id ?? 0, maQueueSongType)),
      playProgress: progress(),
    };
  }

  const picker = playerPicker(state, async (queueId) => {
    const next = await send<FrameState>({action: "player", queueId});
    revision++;
    Object.assign(state, next);
    document.dispatchEvent(new Event("musicbuddy:enabled"));
    adopt(next.queue);
    document.getElementById("mb-switch")?.setAttribute("aria-checked", String(next.enabled));
    for (const listener of listeners) listener(playerState());
  });
  const listeners = new Set<StateListener>();
  let timer: number | undefined;
  let clock: number | undefined;
  let refreshing = false;
  function subscribe(listener: StateListener) {
    void refreshFavorites();
    listeners.add(listener);
    queueMicrotask(() => { if (listeners.has(listener)) listener(playerState()); });
    clock ??= window.setInterval(() => {
      if (document.hidden || !state.queue.playing) return;
      const update = {cmd: 3, playProgress: progress()};
      for (const callback of listeners) callback(update);
    }, 200);
    timer ??= window.setInterval(() => {
      if (refreshing || document.hidden) return;
      refreshing = true;
      const started = revision;
      void send<FrameState>({action: "state"}).then(({queue, enabled, selectedVoice, players, selectedPlayer, weatherCity, scene: selectedScene, dialogRevision}) => {
        if (started !== revision) return;
        const refreshDialog = !!dialogRevision && dialogRevision !== state.dialogRevision;
        state.dialogRevision = dialogRevision;
        if (refreshDialog) for (const callback of listeners) callback({cmd: 4, activated: true});
        state.weatherCity = weatherCity;
        state.players = players;
        state.selectedPlayer = selectedPlayer;
        picker.refresh();
        const toggle = document.getElementById("mb-switch");
        if (toggle instanceof HTMLButtonElement && !toggle.disabled) {
          state.enabled = enabled;
          toggle.setAttribute("aria-checked", String(enabled));
          document.dispatchEvent(new Event("musicbuddy:enabled"));
        }
        const voiceChanged = selectedVoice !== state.selectedVoice;
        const sceneChanged = selectedScene !== state.scene;
        state.scene = selectedScene;
        scene = selectedScene === "default" ? "" : selectedScene;
        state.selectedVoice = selectedVoice;
        const {elapsed: previousTime, ...previous} = state.queue;
        const {elapsed, ...current} = queue;
        const unchanged = !voiceChanged && !sceneChanged && JSON.stringify(previous) === JSON.stringify(current);
        adopt(queue);
        void refreshFavorites();
        if (unchanged && (queue.playing || elapsed === previousTime)) return;
        const update = {
          ...playerState(),
          ...(voiceChanged || sceneChanged ? {timbre: selectedVoice ?? "", setting: settings(selectedVoice)} : {}),
        };
        for (const callback of listeners) callback(update);
      }).catch(() => {}).finally(() => { refreshing = false; });
    }, 1500);
  }

  function unsubscribe(listener: StateListener) {
    listeners.delete(listener);
    if (!listeners.size) {
      window.clearInterval(clock);
      clock = undefined;
      window.clearInterval(timer);
      timer = undefined;
    }
  }

  function settings(voice: string | null) {
    return {
      currentSkinId: "builtin-yuanbao",
      currentSceneId: state.scene,
      [state.accountKey + "_voice_enabled"]: voice ? 1 : 0,
      [state.accountKey + "_timbre"]: voice ?? "",
    };
  }

  function transport(command: Extract<FrameCommand, {action: "transport"}>, callback?: NativeCall["callback"]) {
    void send<PlayerSnapshot>(command).then((queue) => {
      adopt(queue);
      const update = playerState();
      if (callback) callback(update);
      else for (const listener of listeners) listener(update);
    }).catch(() => callback?.(playerState()));
  }

  // A sandbox without allow-forms blocks native submission before QQ's onSubmit runs.
  // Both Enter and a tap activate the submit button. Forward one event to the original
  // handler without navigating the frame or granting permission to submit other forms.
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element && event.target.closest("button.ai_radio_dialog_send");
    if (!(button instanceof HTMLButtonElement) || button.type !== "submit" ||
        button.disabled || event.defaultPrevented) return;
    const form = button.form;
    if (!form?.matches("form.ai_radio_dialog_input")) return;
    event.preventDefault();
    form.dispatchEvent(new SubmitEvent("submit", {bubbles: true, cancelable: true, submitter: button}));
  }, true);

  // Use QQ's per-message title binding, including for history. A global title
  // cache confuses unbound mentions with songs from an unrelated older reply.
  function viewProps(props: unknown): unknown {
    if (!props || typeof props !== "object" || !("onPlayDialogSong" in props) ||
        typeof props.onPlayDialogSong !== "function") return props;
    return {...props, onPlayDialogSong: (binding: {songTitle: string; queueItem?: {songId: number; songType: number}}) => {
      const song = binding.queueItem;
      if (song && Number.isSafeInteger(song.songId) && song.songId > 0) {
        transport({action: "transport", item: null, seek: null, songId: song.songId, songType: song.songType});
      } else if (binding.songTitle) {
        transport({action: "transport", item: null, seek: null, title: binding.songTitle});
      }
    }};
  }

  function native({cmd, params, callback}: NativeCall) {
    if (cmd !== "AIRadioUpdate" || !params) return;
    if (params.cmd === 5 && typeof params.songId === "number" && typeof params.type === "number" && typeof params.favorite === "boolean") {
      const {songId: id, type, favorite} = params;
      const key = favoriteKey(id, type);
      const previous = favorites.get(key);
      void send<{state: boolean[]}>({action: "favorites", songs: [{id, type}], favorite}).then(async ({state: values}) => {
        favorites.set(key, values[0] === true);
        await refreshFavorites(true);
        callback?.(playerState());
      }).catch(() => {
        if (previous !== undefined) favorites.set(key, previous);
        const restored = playerState();
        callback?.(restored);
        for (const listener of listeners) listener(restored);
      });
      return;
    }
    const selectedScene = params.scene && typeof params.scene === "object" && "scene_mode" in params.scene
      ? params.scene.scene_mode
      : params.setting && typeof params.setting === "object" && "currentSceneId" in params.setting
        ? params.setting.currentSceneId : undefined;
    if (params.cmd === 2 && typeof selectedScene === "string" && typeof params.timbre !== "string") {
      const chosen = selectedScene || "default";
      if (!["default", "work", "relax", "sleep", "exercise", "travel"].includes(chosen)) return;
      if (chosen === state.scene) {
        queueMicrotask(() => callback?.({setting: settings(state.selectedVoice)}));
        return;
      }
      const previous = state.scene;
      revision++;
      state.scene = chosen;
      scene = chosen === "default" ? "" : chosen;
      sceneWrite = sceneWrite.catch(() => {}).then(async () => {
        try {
          await send({action: "scene", scene: chosen});
          callback?.({setting: settings(state.selectedVoice)});
        } catch (error) {
          if (state.scene === chosen) {
            state.scene = previous;
            scene = previous === "default" ? "" : previous;
          }
          callback?.({setting: settings(state.selectedVoice)});
          throw error;
        }
      });
      void sceneWrite.catch(() => {});
      return;
    }
    if (params.cmd === 3) {
      queueMicrotask(() => callback?.({
        ...playerState(), sessionId: viewSession, timbre: state.selectedVoice ?? "", setting: settings(state.selectedVoice),
      }));
    }
    if (params.cmd === 2 && typeof params.timbre === "string") {
      if ((params.timbre || null) === state.selectedVoice) {
        queueMicrotask(() => callback?.({timbre: state.selectedVoice ?? "", setting: settings(state.selectedVoice)}));
        return;
      }
      void send<{voice: string | null}>({action: "voice", voice: params.timbre || null}).then(({voice}) => {
        revision++;
        state.selectedVoice = voice;
        callback?.({timbre: voice ?? "", setting: settings(voice)});
      }).catch(() => callback?.({timbre: state.selectedVoice ?? ""}));
    }
    if (params.cmd === 1 || (params.cmd === 2 && typeof params.seek === "number")) {
      const songId = Number(params.songId);
      const seek = typeof params.seek === "number" ? params.seek : null;
      if (params.type !== maQueueSongType && Number.isSafeInteger(songId) && songId > 0 && seek === null) {
        transport({action: "transport", item: null, seek, songId, songType: typeof params.type === "number" ? params.type : 0}, callback);
        return;
      }
      const track = state.queue.tracks.find((entry) => entry.id === (songId || state.queue.current_id));
      if (track) transport({action: "transport", item: track.queue_item_id, seek}, callback);
      else callback?.(playerState());
    }
  }
  return {Service, native, subscribe, unsubscribe, viewProps, queryFavorites, mountPicker: (root: HTMLElement) => { picker.mount(root); }};
}

async function mount(root: HTMLElement) {
  bindPhoneView();
  const send = client(await connect());
  const state = await send<FrameState>({action: "state"});
  qq.__musicbuddyScene = state.scene;
  const bridge = adapters(send, state);
  const refreshChat = bindChatAvailability(root, () => state.enabled);
  document.addEventListener("musicbuddy:enabled", refreshChat);
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.id = "mb-switch";
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-checked", String(state.enabled));
  toggle.textContent = "音乐搭子";
  toggle.onclick = async () => {
    toggle.disabled = true;
    try {
      const {enabled} = await send<{enabled: boolean}>({action: "enable", enabled: !state.enabled});
      state.enabled = enabled;
      refreshChat();
      toggle.setAttribute("aria-checked", String(enabled));
      if (enabled && document.body.dataset.empty) window.parent.postMessage("mb:reload", "*");
    } finally {
      toggle.disabled = false;
    }
  };
  let role: boolean | undefined;
  const attach = () => {
    refreshChat();
    const companion = !!root.querySelector(".ai_radio_page_companion");
    if (role !== companion) {
      role = companion;
      window.parent.postMessage(role ? "mb:role" : "mb:classic", "*");
    }
    bridge.mountPicker(root);
    const bar = root.querySelector(".ai_radio_top_actions, .ai_radio_companion_top_actions");
    if (bar && toggle.parentElement !== bar) bar.append(toggle);
  };
  new MutationObserver(attach).observe(root, {childList: true, subtree: true, attributes: true, attributeFilter: ["class"]});

  // QQ's browser helpers expect storage. The sandbox only gets temporary, empty stores.
  for (const name of ["localStorage", "sessionStorage"]) {
    Object.defineProperty(window, name, {value: isolatedStorage(state.weatherCity)});
  }
  Object.defineProperty(document, "cookie", {get: () => "", set() { /* This frame has no cookies. */ }});
  Object.defineProperty(navigator, "serviceWorker", {value: undefined});
  qq.SPD = {init() { /* The frame does not use upstream analytics. */ }, timing: {}};
  qq.__renderMode__ = 1;
  qq.__ssrFirstPageData__ = "{}";
  // The operator's verified view bundle is already in the sandbox.
  document.dispatchEvent(new Event("musicbuddy:runtime"));
  const registry = qq.webpackJsonp;
  const push = registry.push;
  registry.push = (chunk: Chunk) => {
    const [ids, modules, startup] = chunk;
    if (Object.hasOwn(modules, 496)) {
      modules[496] = (_module, exports) => {
        exports.a = bridge.Service;
        exports.b = () => new bridge.Service();
      };
    }
    if (Object.hasOwn(modules, 572)) {
      modules[572] = (_module, exports) => { exports.a = bridge.native; };
    }
    const nativeFacade = modules[491];
    if (nativeFacade) {
      modules[491] = (module, exports, require) => {
        nativeFacade(module, exports, require);
        const player = exports.a as NativeEvents;
        player.onAIRadioUpdate = bridge.subscribe;
        player.offAIRadioUpdate = bridge.unsubscribe;
        Object.assign(player, {showSingleSongWindow: () => { void send({action: "now-playing"}).catch(() => {}); }});
        Object.assign(player, {querySongsILikeState: bridge.queryFavorites});
      };
    }
    const originalView = modules[623];
    if (originalView) {
      modules[623] = (module, exports, require) => {
        // Advertise the implemented host callbacks to this view. Upstream requests keep MA's QQ client.
        const viewDependencies = new Proxy(require, {
          apply(load, _receiver, args: [number]) {
            const dependency = load(args[0]);
            if (args[0] === 0) {
              return new Proxy(dependency, {
                get(target, key) {
                  const value: unknown = Reflect.get(target, key);
                  if (key !== "createElement" || typeof value !== "function") return value;
                  return (component: unknown, props: unknown, ...children: unknown[]) =>
                    Reflect.apply(value, target, [component, bridge.viewProps(props), ...children]) as unknown;
                },
              });
            }
            // The diary uses the login helper to gate reads and namespace view settings.
            // Only expose the MA source identifier. The sandbox has no QQ cookies.
            if (args[0] === 489) {
              const auth = "q" in dependency ? dependency.q : undefined;
              return {...dependency, q: {...(typeof auth === "object" ? auth : {}), getUin: () => state.accountKey}};
            }
            return args[0] === 494 ? {...dependency, e: true, h: true} : dependency;
          },
        });
        originalView(module, exports, viewDependencies);
      };
    }
    // Register QQ's modules without launching the unrelated WebView routes.
    return push.call(registry, [ids, modules, ids.includes(entryId) ? startup : undefined]);
  };
  document.dispatchEvent(new Event("musicbuddy:modules"));
  await new Promise<void>((resolve, reject) => {
    registry.push([[entryId], {[entryId]: (_module, _exports, require) => {
      try {
        const component = require(623).default;
        qq.ReactDOM.createRoot(root).render(qq.React.createElement(component));
        resolve();
      } catch (error) {
        reject(error instanceof Error ? error : new Error("无法初始化原版界面。"));
      }
    }}, [[entryId]]]);
  });
}

const root = document.getElementById("js_app");
if (root) {
  void mount(root).catch((error: unknown) => {
    root.textContent = error instanceof Error ? error.message : "无法加载 QQ 音乐原版界面。";
  });
}

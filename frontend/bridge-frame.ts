// Adapter for QQ's pinned public MusicBuddy webpack release.
import {bindChatAvailability} from "./chat";
import {playerPicker} from "./players";
import {bindPhoneView} from "./mobile";
import type {PlayerChoice, PlayerSnapshot, Weather} from "./api";

type FrameState = {scene: string; weatherCity: string; players: PlayerChoice[]; selectedPlayer: string | null; accountKey: string; enabled: boolean; queue: PlayerSnapshot; selectedVoice: string | null};
type Reply = {thinking_ms?: number; answer_ms?: number; queue?: PlayerSnapshot; turn: string; reply: string; progress?: string[]; songs: Array<{id: number; title: string}>};
type FrameCommand = {action: "player"; queueId: string} | {action: "state" | "history" | "timbres"} | {action: "chat"; text: string; newSession: boolean; scene: string; intent: string} |
  {action: "scene"; scene: string} |
  {action: "enable"; enabled: boolean} | {action: "hints"; turn: string} |
  {action: "voice"; voice: string | null} | {action: "weather"; city: string} |
  {action: "transport"; item: string | null; seek: number | null; songId?: number; title?: string} |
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
  let scene = state.scene === "default" ? "" : state.scene;
  let sceneWrite = Promise.resolve();
  let viewSession = "ma-musicbuddy";
  const knownTitles = new Set<string>();
  function normalize(title: string) {
    return title.replace(/^《|》$/gu, "").replace(/\s+|[（(][^（）()]*[）)]/gu, "").toLowerCase();
  }
  // Rebuild only the title-to-ID bindings the QQ view needs. Never pass along
  // stream URLs, deep links, tracking data or the full upstream message.
  function dialogText(text: string, songs: Reply["songs"] = []) {
    if (!songs.length || !text.includes("《")) return text;
    const items = songs.map(({id, title}) => {
      knownTitles.add(normalize(title));
      return {itemId: id, mainText: title};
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
  let finalChunk: {msgId: string; msgTimestampMs: number; text: string} | undefined;
  async function service({module, method, param = {}}: ServiceCall) {
    if (module === assistant && method === "GetSessionHistory") {
      const history = await send<Array<{text: string; msgType: number; songs?: Reply["songs"]}>>({action: "history"});
      const msgList = history.map(({songs, ...message}) => ({
        ...message, text: message.msgType === 2 ? dialogText(message.text, songs) : message.text,
      }));
      if (!state.enabled && !msgList.length) document.body.dataset.empty = "true";
      return {code: 0, data: {retCode: 0, msgList}};
    }
    if (module === assistant && method === "PollMessageChunk" && finalChunk && param.msgID === finalChunk.msgId) {
      const chunk = finalChunk;
      finalChunk = undefined;
      return {code: 0, data: {retCode: 1, respMsg: [{...chunk, chunkIdx: 1, isLastChunk: 1}]}};
    }
    if (module === assistant && method === "AiAssist" && typeof param.userMsgText === "string") {
      try {
        const context = chatContext(param.hintPayload, scene);
        if (context.intent === "proactive" || param.userMsgText.trim() === "轮询请求") {
          // QQ's background probe must never become an ordinary utterance.
          throw new Error("No background message");
        }
        if (!state.enabled) return {code: -1, msg: "请先打开右上角的音乐搭子。"};
        await sceneWrite;
        const result = await send<Reply>({
          action: "chat", text: param.userMsgText, newSession: !param.sessionID,
          ...context,
        });
        if (!param.sessionID) viewSession = "ma-musicbuddy-" + result.turn;
        if (result.queue) {
          adopt(result.queue);
          const update = playerState();
          for (const callback of listeners) callback(update);
        }
        const reply = dialogText(result.reply, result.songs);
        const split = reply.indexOf("<agent-text");
        finalChunk = undefined;
        if (result.thinking_ms && result.answer_ms && split > 0) {
          finalChunk = {msgId: result.turn, text: reply.slice(split), msgTimestampMs: result.answer_ms};
        }
        return {
          code: 0,
          data: {
            retCode: 0, sessionID: viewSession, userMsgID: param.userMsgClientKey,
            respMsg: {
              text: finalChunk ? reply.slice(0, split) : reply, msgId: result.turn, chunkIdx: 0,
              isLastChunk: finalChunk ? 0 : 1, msgTimestampMs: result.thinking_ms || Date.now(),
              ...(result.progress?.length ? {agentState: {agentStateText: result.progress.join("\n")}} : {}),
            },
          },
        };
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
    }));
    return {
      cmd: 3, songList, description: state.queue.description ?? "", status: playing ? 1 : 0, currentSongInfo: songList[index],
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
      void send<FrameState>({action: "state"}).then(({queue, enabled, selectedVoice, players, selectedPlayer, weatherCity, scene: selectedScene}) => {
        if (started !== revision) return;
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

  // QQ renders a song button even when a reply mentions a title without an ID.
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element && event.target.closest(".ai_radio_dialog_song_title");
    if (!button) return;
    const title = button.textContent.trim().replace(/^《|》$/gu, "");
    if (!title || knownTitles.has(normalize(title))) return;
    event.stopPropagation();
    transport({action: "transport", item: null, seek: null, title});
  }, true);

  function native({cmd, params, callback}: NativeCall) {
    if (cmd !== "AIRadioUpdate" || !params) return;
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
      if (params.type === 0 && Number.isSafeInteger(songId) && songId > 0 && seek === null) {
        transport({action: "transport", item: null, seek, songId}, callback);
        return;
      }
      const track = state.queue.tracks.find((entry) => entry.id === (songId || state.queue.current_id));
      if (track) transport({action: "transport", item: track.queue_item_id, seek}, callback);
      else callback?.(playerState());
    }
  }
  return {Service, native, subscribe, unsubscribe, mountPicker: (root: HTMLElement) => { picker.mount(root); }};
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
      };
    }
    const originalView = modules[623];
    if (originalView) {
      modules[623] = (module, exports, require) => {
        // Advertise the implemented host callbacks to this view. Upstream requests keep MA's QQ client.
        const viewDependencies = new Proxy(require, {
          apply(load, _receiver, args: [number]) {
            const dependency = load(args[0]);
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

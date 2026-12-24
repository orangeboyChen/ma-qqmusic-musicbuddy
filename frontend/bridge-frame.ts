// Adapter for QQ's pinned public MusicBuddy webpack release.
import type {PlayerSnapshot, Weather} from "./api";

type FrameState = {queue: PlayerSnapshot; selectedVoice: string | null};
type Reply = {turn: string; reply: string; progress?: string[]; songs: Array<{id: number; title: string}>};
type FrameCommand = {action: "state" | "queue"} | {action: "chat"; text: string; newSession: boolean; scene: string} |
  {action: "voice"; voice: string | null} | {action: "weather"; city: string} |
  {action: "transport"; item: string | null; seek: number | null} |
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
};

const qq = window as unknown as QQWindow;
const entry = "https://y.qq.com/n3/wk_v20/entry/";
const react = "https://y.qq.com/lib/commercial/h5/";
const assistant = "music.aiAssistant.AiAssistantCtrlCenter";
const companionModule = "music.modio.ModioCompanion";
const entryId = "ma-musicbuddy-bridge";
const musicBuddyChunks = [0, 1, 2, 3, 4, 5, 6, 7, 24];
const maQueueSongType = -1;

function isolatedStorage(): Pick<Storage, "getItem" | "setItem" | "removeItem" | "clear" | "length" | "key"> {
  const items = new Map<string, string>();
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
      if (event.source !== window.parent || event.origin !== new URL(document.URL).origin ||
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
    }, 40000);
    pending.set(id, {resolve: (value) => { resolve(value as T); }, reject, timer});
    port.postMessage({...command, id});
  });
}

function loadScript(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = url;
    script.async = false;
    script.onload = () => { resolve(); };
    script.onerror = () => { reject(new Error("无法加载 QQ 音乐原版资源。")); };
    document.head.append(script);
  });
}

function originalReply(result: Reply) {
  if (!result.songs.length) {
    if (/当前功能暂不可用.{0,8}请升级至最新版QQ音乐/.test(result.reply)) {
      return "QQ 音乐暂未提供选歌结果。服务端提示“当前功能暂不可用，请升级至最新版本 QQ 音乐”。";
    }
    if (/^(根据你的喜好，我找到了以下歌曲|已为你精心挑选一批歌曲|为你找到一些超赞的音乐)[，,][^\n]*$/.test(result.reply.trim())) {
      return "QQ 音乐搭子没有返回曲目，这次没有歌曲可加入待播列表。";
    }
    return result.reply;
  }
  const items = result.songs.map((song) => ({ID: String(song.id), itemId: song.id, mainText: song.title}));
  const bytes = new TextEncoder().encode(JSON.stringify({type: 0, items}));
  const data = btoa(String.fromCharCode(...bytes));
  return `${result.reply}\n<music-content data="${data}"/>`;
}

function originalScene(hint: unknown, fallback: string) {
  if (typeof hint === "string" && hint) {
    try {
      const value: unknown = JSON.parse(hint);
      if (value && typeof value === "object" && "scene_mode" in value && typeof value.scene_mode === "string") {
        return value.scene_mode;
      }
    } catch { /* The original view also supplies plain hints. */ }
  }
  return fallback;
}

function adapters(send: ReturnType<typeof client>, state: FrameState) {
  let scene = "";
  async function service({module, method, param = {}}: ServiceCall) {
    if (module === assistant && method === "AiAssist" && typeof param.userMsgText === "string") {
      try {
        const result = await send<Reply>({
          action: "chat", text: param.userMsgText, newSession: !param.sessionID,
          scene: originalScene(param.hintPayload, scene),
        });
        return {
          code: 0,
          data: {
            retCode: 0, sessionID: "ma-musicbuddy", userMsgID: param.userMsgClientKey,
            respMsg: {
              text: originalReply(result), msgId: result.turn, chunkIdx: 0, isLastChunk: 1,
              ...(result.progress?.length ? {agentState: {agentStateText: result.progress.join("\n")}} : {}),
            },
          },
        };
      } catch (error) {
        return {code: -1, msg: error instanceof Error ? error.message : "音乐搭子暂时没有回应。"};
      }
    }
    if (module === assistant && method === "GetHint") return {code: 0, data: {retCode: 0, hints: []}};
    if (module === "music.modio.ModioWeather" && method === "GetWeather" && typeof param.CityName === "string") {
      try {
        const data = await send<Weather>({action: "weather", city: param.CityName});
        return {code: 0, data};
      } catch (error) {
        return {code: -1, msg: error instanceof Error ? error.message : "天气请求失败。"};
      }
    }
    if (module === "music.modio.ModioTTS" && method === "GetTimbreList") {
      return {code: 0, data: {timbres: []}};
    }
    if (module === companionModule) {
      const operation = method === "GetCompanionConfig" ? "config" : method === "GetCompanionSongHistory" ? "songs" :
        method === "GetCompanionStory" ? "story" : undefined;
      if (operation) {
        try {
          const data = await send<Record<string, unknown>>({
            action: "companion", operation, cursor: typeof param.cursor === "string" ? param.cursor : "",
          });
          if (operation === "config") delete document.body.dataset.rolesUnavailable;
          return {code: 0, data};
        } catch (error) {
          if (operation === "config") document.body.dataset.rolesUnavailable = "true";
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
    const {tracks, current_id, elapsed, playing} = state.queue;
    const index = tracks.findIndex((track) => track.id === current_id);
    const cover = tracks[index]?.cover;
    const currentCover = cover ? new URL(cover, window.location.origin).href : "";
    document.body.style.setProperty("--current-cover", currentCover ? `url(${JSON.stringify(currentCover)})` : "none");
    const songList = tracks.map((track) => ({
      id: track.id, name: track.title, singer: track.artist,
      imgUrl: track.cover ? new URL(track.cover, window.location.origin).href : "", type: maQueueSongType,
    }));
    return {
      cmd: 3, songList, status: playing ? 1 : 0, currentSongInfo: songList[index],
      playProgress: {currentTime: elapsed * 1000, totalDuration: (tracks[index]?.duration ?? 0) * 1000},
    };
  }

  const listeners = new Set<StateListener>();
  let timer: number | undefined;
  let refreshing = false;
  function subscribe(listener: StateListener) {
    listeners.add(listener);
    queueMicrotask(() => { if (listeners.has(listener)) listener(playerState()); });
    timer ??= window.setInterval(() => {
      if (refreshing || document.hidden) return;
      refreshing = true;
      void send<PlayerSnapshot>({action: "queue"}).then((queue) => {
        state.queue = queue;
        const update = playerState();
        for (const callback of listeners) callback(update);
      }).catch(() => {}).finally(() => { refreshing = false; });
    }, 5000);
  }

  function unsubscribe(listener: StateListener) {
    listeners.delete(listener);
    if (!listeners.size) {
      window.clearInterval(timer);
      timer = undefined;
    }
  }

  function native({cmd, params, callback}: NativeCall) {
    if (cmd !== "AIRadioUpdate" || !params) return;
    if (params.cmd === 2 && params.scene && typeof params.scene === "object" && "scene_mode" in params.scene) {
      const mode = params.scene.scene_mode;
      if (typeof mode === "string") scene = mode;
    }
    if (params.cmd === 3) {
      queueMicrotask(() => callback?.({
        ...playerState(), setting: {guest_voice_enabled: state.selectedVoice ? 1 : 0},
      }));
    }
    if (params.cmd === 2 && typeof params.timbre === "string") {
      void send<{voice: string | null}>({action: "voice", voice: params.timbre || null}).then(({voice}) => {
        state.selectedVoice = voice;
        callback?.({timbre: voice ?? "", setting: {guest_voice_enabled: voice ? 1 : 0}});
      }).catch(() => callback?.({timbre: state.selectedVoice ?? ""}));
    }
    if (params.cmd === 1 || (params.cmd === 2 && typeof params.seek === "number")) {
      const track = params.type === maQueueSongType
        ? state.queue.tracks.find((track) => track.id === params.songId)
        : undefined;
      const seek = typeof params.seek === "number" ? params.seek : null;
      void send<PlayerSnapshot>({action: "transport", item: track?.queue_item_id ?? null, seek}).then((queue) => {
        state.queue = queue;
        const update = playerState();
        if (callback) callback(update);
        else for (const listener of listeners) listener(update);
      }).catch(() => callback?.(playerState()));
    }
  }
  return {Service, native, subscribe, unsubscribe};
}

async function mount(root: HTMLElement) {
  const send = client(await connect());
  const bridge = adapters(send, await send<FrameState>({action: "state"}));

  // QQ's browser helpers expect storage. The sandbox only gets temporary, empty stores.
  for (const name of ["localStorage", "sessionStorage"]) {
    Object.defineProperty(window, name, {value: isolatedStorage()});
  }
  Object.defineProperty(document, "cookie", {get: () => "", set() { /* This frame has no cookies. */ }});
  Object.defineProperty(navigator, "serviceWorker", {value: undefined});
  qq.SPD = {init() { /* The frame does not use upstream analytics. */ }, timing: {}};
  qq.__renderMode__ = 1;
  qq.__ssrFirstPageData__ = "{}";
  const base = document.createElement("base");
  base.href = "https://y.qq.com/";
  document.head.append(base);

  await Promise.all([
    `${react}react-18.2.0.min.js`, `${react}react-dom-18.2.0.min.js`,
    `${entry}runtime.d6111369e38e3617f3fc.bundle.js`,
  ].map(loadScript));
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
            return args[0] === 494 ? {...dependency, e: true} : dependency;
          },
        });
        originalView(module, exports, viewDependencies);
      };
    }
    // Register QQ's modules without launching the unrelated WebView routes.
    return push.call(registry, [ids, modules, ids.includes(entryId) ? startup : undefined]);
  };
  await Promise.all([
    "react-vendor.chunk.8d383bf0d.js", "tencent-sdk.chunk.d976d0dad.js",
    "vendors.chunk.1a357edf8.js", "index.chunk.20f4a4525.js",
  ].map((name) => loadScript(entry + name)));

  await new Promise<void>((resolve, reject) => {
    registry.push([[entryId], {[entryId]: (_module, _exports, require) => {
      require.p = entry + "/";
      Promise.all(musicBuddyChunks.map((id) => require.e(id))).then(() => {
        const component = require(623).default;
        qq.ReactDOM.createRoot(root).render(qq.React.createElement(component));
        resolve();
      }).catch(reject);
    }}, [[entryId]]]);
  });
}

const root = document.getElementById("js_app");
if (root) {
  void mount(root).catch((error: unknown) => {
    root.textContent = error instanceof Error ? error.message : "无法加载 QQ 音乐原版界面。";
  });
}

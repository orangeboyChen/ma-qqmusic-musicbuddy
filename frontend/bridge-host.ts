import {mountPhoneControls} from "./mobile";
import {fitEmbeddedView} from "./embedded";
import * as z from "zod/mini";

import {api, type Coordinates} from "./api";

const command = z.discriminatedUnion("action", [
  z.object({action: z.literal("state"), id: z.int()}),
  z.object({action: z.literal("player"), id: z.int(), queueId: z.string()}),
  z.object({action: z.literal("enable"), id: z.int(), enabled: z.boolean()}),
  z.object({action: z.literal("scene"), id: z.int(), scene: z.string()}),
  z.object({action: z.literal("history"), id: z.int()}),
  z.object({action: z.literal("timbres"), id: z.int()}),
  z.object({
    action: z.literal("chat"), id: z.int(), text: z.string(), newSession: z.boolean(),
    scene: z.string(), intent: z.string(), clientKey: z.string(),
  }),
  z.object({action: z.literal("poll"), id: z.int(), turn: z.string(), cursor: z.int()}),
  z.object({action: z.literal("abort"), id: z.int(), turn: z.string()}),
  z.object({action: z.literal("now-playing"), id: z.int()}),
  z.object({action: z.literal("favorites"), id: z.int(), songs: z.array(z.object({id: z.int(), type: z.int()})), favorite: z.optional(z.boolean())}),
  z.object({action: z.literal("hints"), id: z.int(), turn: z.string()}),
  z.object({action: z.literal("voice"), id: z.int(), voice: z.nullable(z.string())}),
  z.object({action: z.literal("weather"), id: z.int(), city: z.string()}),
  z.object({action: z.literal("transport"), id: z.int(), item: z.nullable(z.string()), seek: z.nullable(z.number()), songId: z.optional(z.int()), title: z.optional(z.string()), songType: z.optional(z.int())}),
  z.object({action: z.literal("companion"), id: z.int(), operation: z.enum(["config", "songs", "story"]), cursor: z.string()}),
]);

const frame = document.querySelector("#original");
const account = document.querySelector("#account");
const accountField = document.querySelector("#account-field");
const status = document.querySelector("#connection");
if (!(frame instanceof HTMLIFrameElement) || !(account instanceof HTMLSelectElement) ||
    !(accountField instanceof HTMLElement) || !(status instanceof HTMLElement)) {
  throw new Error("Missing MusicBuddy bridge controls");
}

// Keep the scoped provider URL in the trusted host. The child gets no MA address.
async function originalDocument() {
  const response = await fetch(api.pageUrl("frame"), {credentials: "omit"});
  if (!response.ok) throw new Error("请先按插件文档安装并校验 QQ 音乐原版界面资源。");
  const html = await response.text();
  const origin = new URL(response.url).origin;
  const authorized = returnedLocation() ? '<meta name="mb-location-approved" content="1">' : "";
  return html.replace("__COVERS__", origin)
    .replace("<head>", '<head>' + authorized + '<meta name="ma-origin" content="' + origin + '">');
}

function returnedLocation(): Coordinates | undefined {
  const raw = new URLSearchParams(window.location.hash.slice(1)).get("mb-location");
  if (!raw) return undefined;
  const parts = raw.split(",").map(Number);
  const [latitude, longitude] = parts;
  if (parts.length !== 2 || latitude === undefined || longitude === undefined ||
      !Number.isFinite(latitude) || !Number.isFinite(longitude) ||
      Math.abs(latitude) > 90 || Math.abs(longitude) > 180) return undefined;
  return {latitude, longitude};
}

function deviceLocation(): Promise<Coordinates> {
  return new Promise((resolve, reject) => {
    const fallback = () => { reject(new Error("无法获取设备位置，请在原版天气面板手动选择城市。")); };
    const saved = returnedLocation();
    if (saved) { resolve(saved); return; }
    if (!("geolocation" in navigator) || !window.isSecureContext) {
      reject(new Error("浏览器定位需要 HTTPS。也可以在原版天气面板手动选择城市。"));
      return;
    }
    if (window.origin === "null") {
      // MA deliberately sandboxes provider pages. Only the permission helper runs outside it;
      // the original QQ frame stays isolated and never receives the provider session URL.
      if (window.parent !== window) {
        reject(new Error("当前嵌入页不允许定位，请在新标签页打开音乐搭子后重试。"));
        return;
      }
      const target = new URL("/musicbuddy/location/", window.location.href);
      target.hash = new URLSearchParams({return: api.pageUrl("").pathname}).toString();
      window.location.assign(target.href);
      return;
    }
    navigator.geolocation.getCurrentPosition(({coords}) => {
      resolve({latitude: Number(coords.latitude.toFixed(2)), longitude: Number(coords.longitude.toFixed(2))});
    }, fallback, {enableHighAccuracy: false, maximumAge: 300000, timeout: 10000});
  });
}

async function dispatch(message: z.output<typeof command>, select: HTMLSelectElement) {
  switch (message.action) {
    case "favorites":
      return api.favorites(message.songs, select.value, message.favorite);
    case "now-playing": {
      const {queue} = await api.load();
      if (!queue.player_id) throw new Error("请先选择播放器。");
      // MA's Default layout already handles these query parameters on desktop
      // and phone. The isolated QQ frame never receives the parent DOM or URL.
      const embedded = window.frameElement?.getAttribute("src")?.startsWith("/assets/musicbuddy/connected.html#");
      const target = new URL(embedded ? window.parent.location.href : "/", window.location.origin);
      const route = new URL(target.hash.startsWith("#/") ? target.hash.slice(1) : "/", target.origin);
      route.searchParams.set("player", queue.player_id);
      route.searchParams.set("showFullscreenPlayer", "1");
      target.hash = route.pathname + route.search;
      // Let the owning MA document follow its own link. Assigning the parent's
      // Location from an iframe is blocked by the host frame's navigation sandbox.
      const owner = embedded ? window.parent.document : document;
      const link = owner.createElement("a");
      link.href = target.href;
      link.hidden = true;
      owner.body.append(link);
      link.click();
      link.remove();
      return {};
    }
    case "state":
    case "player": {
      const {queue, selected_voice, enabled, players, selected_player, weather_city, scene, dialog_revisions} = message.action === "player"
        ? await api.selectPlayer(message.queueId) : await api.load();
      return {queue, accountKey: select.value, enabled: enabled ?? false, selectedVoice: selected_voice,
        players, selectedPlayer: selected_player, weatherCity: weather_city ?? "", scene: scene ?? "default", dialogRevision: dialog_revisions?.[select.value] ?? ""};
    }
    case "enable":
      return api.enable(message.enabled, select.value);
    case "scene":
      return api.setScene(message.scene);
    case "history":
      return api.history(select.value);
    case "timbres":
      return api.timbres(select.value);
    case "chat": {
      const text = message.text.trim();
      if (!text || text.length > 1000 || !select.value) throw new Error("请选择已连接的 QQ 音乐账号并输入消息。");
      return api.chat(text, select.value, message.newSession, message.scene, message.intent, message.clientKey);
    }
    case "poll": {
      const data = await api.pollChat(message.turn, message.cursor);
      return {...data, queue_error: data.result?.queue_error};
    }
    case "abort":
      return api.abortChat(message.turn);
    case "hints":
      return api.hints(message.turn);
    case "voice":
      return api.setVoice(message.voice);
    case "weather": {
      if (message.city.trim()) return api.weather(message.city, select.value);
      const {weather_city} = await api.load();
      if (weather_city?.trim()) return api.weather("", select.value);
      return api.weather("", select.value, await deviceLocation());
    }
    case "transport":
      return api.transport(message.item, message.seek, select.value, message.songId, message.title, message.songType);
    case "companion":
      return api.companion(message.operation, message.cursor, select.value);
  }
}

async function mount(frame: HTMLIFrameElement, account: HTMLSelectElement, field: HTMLElement, status: HTMLElement) {
  fitEmbeddedView();
  function report(message: string) {
    status.textContent = message;
    status.hidden = !message;
  }
  try {
    const {accounts} = await api.load();
    if (!accounts.length) {
      report("请先在 Music Assistant 连接 QQ 音乐源。");
      frame.hidden = true;
      return;
    }
    for (const entry of accounts) account.add(new Option(entry.name, entry.id));
    field.hidden = accounts.length < 2;
    const original = await originalDocument();
    let port: MessagePort | undefined;
    window.addEventListener("message", (event: MessageEvent<unknown>) => {
      const child = frame.contentWindow;
      if (!child || event.source !== child || event.origin !== "null") return;
      if (event.data === "mb:reload") {
        port?.close();
        frame.srcdoc = original;
        return;
      }
      if (event.data !== "musicbuddy:ready") return;
      port?.close();
      const {port1, port2} = new MessageChannel();
      port = port1;
      port1.onmessage = async (event: MessageEvent<unknown>) => {
        const result = command.safeParse(event.data);
        if (!result.success) return;
        const {id} = result.data;
        try {
          const value = await dispatch(result.data, account);
          if (["chat", "voice", "weather", "transport"].includes(result.data.action)) report("");
          if ("queue_error" in value && typeof value.queue_error === "string") {
            report(value.queue_error);
          }
          port1.postMessage({id, value});
        } catch (error) {
          const message = error instanceof Error ? error.message : "暂时无法完成请求。";
          if (!["hints", "poll", "abort"].includes(result.data.action) && (result.data.action !== "companion" || result.data.operation !== "config")) report(message);
          port1.postMessage({id, error: message});
        }
      };
      child.postMessage("musicbuddy:connect", "*", [port2]);
    });
    account.addEventListener("change", () => {
      port?.close();
      frame.srcdoc = original;
    });
    mountPhoneControls(frame);
    frame.srcdoc = original;
  } catch (error) {
    report(error instanceof Error ? error.message : "无法连接 Music Assistant。");
  }
}

void mount(frame, account, accountField, status);

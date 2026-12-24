import * as z from "zod/mini";

import {api, type Coordinates} from "./api";

const command = z.discriminatedUnion("action", [
  z.object({action: z.literal("state"), id: z.int()}),
  z.object({action: z.literal("queue"), id: z.int()}),
  z.object({action: z.literal("chat"), id: z.int(), text: z.string(), newSession: z.boolean(), scene: z.string()}),
  z.object({action: z.literal("voice"), id: z.int(), voice: z.nullable(z.string())}),
  z.object({action: z.literal("weather"), id: z.int(), city: z.string()}),
  z.object({action: z.literal("transport"), id: z.int(), item: z.nullable(z.string()), seek: z.nullable(z.number())}),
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

const originalFrame = "/qqmusic-musicbuddy/frame";

function deviceLocation(): Promise<Coordinates> {
  return new Promise((resolve, reject) => {
    const fallback = () => { reject(new Error("无法获取设备位置，请在原版天气面板手动选择城市。")); };
    if (!window.isSecureContext) {
      fallback();
      return;
    }
    navigator.geolocation.getCurrentPosition(({coords}) => {
      resolve({latitude: Number(coords.latitude.toFixed(2)), longitude: Number(coords.longitude.toFixed(2))});
    }, fallback, {enableHighAccuracy: false, maximumAge: 300000, timeout: 10000});
  });
}

async function dispatch(message: z.output<typeof command>, select: HTMLSelectElement) {
  switch (message.action) {
    case "state": {
      const {queue, selected_voice} = await api.load();
      return {queue, selectedVoice: selected_voice};
    }
    case "queue":
      return (await api.load()).queue;
    case "chat": {
      const text = message.text.trim();
      if (!text || text.length > 1000 || !select.value) throw new Error("请选择已连接的 QQ 音乐账号并输入消息。");
      return api.chat(text, select.value, message.newSession, message.scene);
    }
    case "voice":
      return api.setVoice(message.voice);
    case "weather":
      return api.weather(message.city, select.value, message.city ? undefined : await deviceLocation());
    case "transport":
      return api.transport(message.item, message.seek);
    case "companion":
      return api.companion(message.operation, message.cursor, select.value);
  }
}

async function mount(frame: HTMLIFrameElement, account: HTMLSelectElement, field: HTMLElement, status: HTMLElement) {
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
    let port: MessagePort | undefined;
    window.addEventListener("message", (event: MessageEvent<unknown>) => {
      const child = frame.contentWindow;
      if (!child || event.source !== child || event.origin !== "null" || event.data !== "musicbuddy:ready") return;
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
          port1.postMessage({id, value});
        } catch (error) {
          const message = error instanceof Error ? error.message : "暂时无法完成请求。";
          if (result.data.action !== "companion" || result.data.operation !== "config") report(message);
          port1.postMessage({id, error: message});
        }
      };
      child.postMessage("musicbuddy:connect", "*", [port2]);
    });
    account.addEventListener("change", () => {
      port?.close();
      frame.src = originalFrame;
    });
    frame.src = originalFrame;
  } catch (error) {
    report(error instanceof Error ? error.message : "无法连接 Music Assistant。");
  }
}

void mount(frame, account, accountField, status);

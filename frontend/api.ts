import * as z from "zod/mini";

const option = z.object({id: z.string(), name: z.string()});
const queueTrack = z.object({
  id: z.int(), queue_item_id: z.string(), title: z.string(), artist: z.string(), duration: z.number(), cover: z.string(),
});
const queue = z.object({
  description: z.optional(z.string()), tracks: z.array(queueTrack), current_id: z.nullable(z.int()), elapsed: z.number(), playing: z.boolean(),
});
export type PlayerSnapshot = z.output<typeof queue>;

const player = z.object({id: z.string(), name: z.string(), available: z.boolean(), playing: z.boolean()});
export type PlayerChoice = z.output<typeof player>;
const pageState = z.object({
  scene: z.optional(z.string()),
  weather_city: z.optional(z.string()),
  players: z.array(player), selected_player: z.nullable(z.string()),
  accounts: z.array(option), enabled: z.optional(z.boolean()),
  voices: z.array(option),
  selected_voice: z.nullable(z.string()),
  queue,
});

const song = z.object({id: z.int(), title: z.string()});
const weather = z.object({
  AreaName: z.optional(z.string()), Phenomena: z.optional(z.string()),
  Temperature: z.optional(z.string()), PhenomenaIcon: z.optional(z.string()),
});
export type Weather = z.output<typeof weather>;
export type Coordinates = {latitude: number; longitude: number};
const reply = z.object({
  turn: z.string(), thinking_ms: z.optional(z.int()), answer_ms: z.optional(z.int()),
  reply: z.string(),
  progress: z.optional(z.array(z.string())),
  songs: z.array(song), queue: z.optional(queue), queue_error: z.optional(z.string()),
});

const serverError = z.object({error: z.string()});

function pageUrl(path: string) {
  const providerPath = window.location.pathname.startsWith("/provider_page/")
    ? window.location.pathname
    : window.location.hash.slice(1);
  if (!/^\/provider_page\/[A-Za-z0-9_-]+\/$/.test(providerPath)) {
    throw new Error("请从 Music Assistant 的插件菜单打开 QQ音乐 · 音乐搭子。");
  }
  return new URL(providerPath + path, window.location.href);
}

async function request<T>(
  path: string,
  schema: z.ZodMiniType<T>,
  body?: Record<string, string | number | boolean | null>,
): Promise<T> {
  const response = await fetch(
    pageUrl(path),
    body === undefined
      ? {credentials: "omit"}
      : {
          method: "POST",
          credentials: "omit",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(body),
        },
  );
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const result = serverError.safeParse(data);
    if (result.success) throw new Error(result.data.error);
    if (response.status === 410 || response.status === 401) {
      throw new Error("页面会话已失效，请从 MA 重新打开音乐搭子。");
    }
    if (response.status === 403) {
      throw new Error("没有访问权限，请检查 MA 账号的队列控制权限和网页控制台开关。");
    }
    throw new Error(`音乐搭子请求失败（HTTP ${String(response.status)}），请查看 MA 服务端日志。`);
  }
  const result = schema.safeParse(data);
  if (!result.success) {
    throw new Error("音乐搭子返回了无法识别的数据。");
  }
  return result.data;
}

export const api = {
  pageUrl,
  load() {
    return request("state", pageState);
  },
  setScene(scene: string) {
    return request("scene", z.object({scene: z.string()}), {scene});
  },
  selectPlayer(queueId: string) {
    return request("player", pageState, {queue_id: queueId});
  },
  chat(message: string, accountId: string, newSession: boolean, scene: string, intent: string) {
    return request("chat", reply, {message, account_id: accountId, new_session: newSession, scene, intent, sync_queue: true});
  },
  enable(enabled: boolean, accountId: string) {
    return request("enabled", z.object({enabled: z.boolean()}), {enabled, account_id: accountId});
  },
  history(accountId: string) {
    return request("history", z.array(z.object({
      msgType: z.int(), songs: z.optional(z.array(song)), text: z.string(), msgTimestampMs: z.nullable(z.number()), hintPayload: z.string(),
    })), {account_id: accountId});
  },
  timbres(accountId: string) {
    return request("timbres", z.array(z.object({
      id: z.string(), name: z.string(), description: z.string(), image_url: z.string(),
    })), {account_id: accountId});
  },
  hints(turn: string) {
    return request("hints", z.array(z.object({text: z.string()})), {turn});
  },
  setVoice(voice: string | null) {
    return request("voice", z.object({voice: z.nullable(z.string())}), {voice});
  },
  weather(city: string, accountId: string, coordinates?: Coordinates) {
    return request("weather", weather, {city, account_id: accountId, ...coordinates});
  },
  transport(item: string | null, seek: number | null, accountId: string, songId?: number, title?: string) {
    return request("transport", queue, {item, seek, account_id: accountId, song_id: songId ?? null, title: title ?? null});
  },
  companion(operation: string, cursor: string, accountId: string) {
    return request("companion", z.record(z.string(), z.unknown()), {operation, cursor, account_id: accountId});
  },
};

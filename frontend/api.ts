import * as z from "zod/mini";

const option = z.object({id: z.string(), name: z.string()});

const pageState = z.object({
  accounts: z.array(option),
  voices: z.array(option),
  players: z.array(option),
  selected_voice: z.nullable(z.string()),
});

const song = z.object({id: z.int(), title: z.string()});
const reply = z.object({
  turn: z.string(),
  reply: z.string(),
  songs: z.array(song),
});

const queued = z.object({
  tracks: z.int(),
  clips: z.int(),
  skipped_songs: z.array(z.int()),
  songs_without_narration: z.array(z.int()),
});

const serverError = z.object({error: z.string()});
const emptyResult = z.object({});

export type Song = z.output<typeof song>;
export type Option = z.output<typeof option>;

async function request<T>(
  path: string,
  schema: z.ZodMiniType<T>,
  body?: Record<string, string | boolean | null>,
): Promise<T> {
  const response = await fetch(
    `./${path}`,
    body === undefined
      ? undefined
      : {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(body),
        },
  );
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const result = serverError.safeParse(data);
    throw new Error(
      result.success ? result.data.error : "页面会话可能已过期，请从 MA 重新打开音乐搭子。",
    );
  }
  const result = schema.safeParse(data);
  if (!result.success) {
    throw new Error("音乐搭子返回了无法识别的数据。");
  }
  return result.data;
}

export const api = {
  load() {
    return request("state", pageState);
  },
  chat(message: string, accountId: string, newSession = false) {
    return request("chat", reply, {message, account_id: accountId, new_session: newSession});
  },
  setVoice(voice: string | null) {
    return request("voice", z.object({voice: z.nullable(z.string())}), {voice});
  },
  reset() {
    return request("reset", emptyResult, {});
  },
  enqueue(turn: string, queueId: string, timbre: string | null) {
    return request("queue", queued, {turn, queue_id: queueId, timbre});
  },
};

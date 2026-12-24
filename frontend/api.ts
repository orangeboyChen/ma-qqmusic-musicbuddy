import * as z from "zod/mini";

const option = z.object({id: z.string(), name: z.string()});
const queueTrack = z.object({
  id: z.int(), title: z.string(), artist: z.string(), duration: z.number(), cover: z.string(),
});
const queue = z.object({
  tracks: z.array(queueTrack), current_id: z.nullable(z.int()), elapsed: z.number(), playing: z.boolean(),
});
export type PlayerSnapshot = z.output<typeof queue>;

const pageState = z.object({
  accounts: z.array(option),
  voices: z.array(option),
  selected_voice: z.nullable(z.string()),
  queue,
});

const song = z.object({id: z.int(), title: z.string()});
const reply = z.object({
  turn: z.string(),
  reply: z.string(),
  songs: z.array(song),
});

const serverError = z.object({error: z.string()});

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
};

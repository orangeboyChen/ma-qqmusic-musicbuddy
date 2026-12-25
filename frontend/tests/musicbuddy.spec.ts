import {expect, test, type Page} from "@playwright/test";

async function originalFixture(page: Page) {
  await page.route("**/frame", async (route) => {
    const assets = await page.request.get("/provider_page/local-preview/bridge-frame.js");
    const adapter = await assets.text();
    const style = await page.request.get("/provider_page/local-preview/frame.html");
    const view = (await style.text()).replace("__NONCE__", "testnonce").replace("<!-- local scripts -->",
      () => '<script nonce="testnonce">' + fixtureRuntime + "\n" + adapter + '</script>');
    await route.fulfill({contentType: "text/plain", body:view,headers: {"Access-Control-Allow-Origin":"*"}});
  });
}

test.beforeEach(async ({request}) => {
  expect((await request.post("/provider_page/local-preview/reset", {data: {}})).ok()).toBeTruthy();
  expect((await request.post("/provider_page/local-preview/scene", {data: {scene: "default"}})).ok()).toBeTruthy();
  expect((await request.post("/fixture/weather-city", {data: {city: ""}})).ok()).toBeTruthy();
  expect((await request.post("/provider_page/local-preview/player", {data: {queue_id: "speaker"}})).ok()).toBeTruthy();
  expect((await request.post("/provider_page/local-preview/enabled", {data: {account_id: "qq-test", enabled: true}})).ok()).toBeTruthy();
});

for (const [code, expected] of [
  [500, "HTTP 500"],
  [410, "页面会话已失效"],
  [403, "没有访问权限"],
] as const) {
  test(`reports MA state errors accurately (HTTP ${String(code)})`, async ({page}) => {
    await page.route("**/state", (route) => route.fulfill({
      status: code, contentType: "text/plain", body: "Unavailable",
      headers: {"Access-Control-Allow-Origin": "*"},
    }));
    await page.goto("/");
    await expect(page.getByRole("status")).toContainText(expected);
  });
}

test("shows the original view with its queue, chat, voice and device location", async ({page, context}) => {
  await context.grantPermissions(["geolocation"], {origin: "http://127.0.0.1:8896"});
  await context.setGeolocation({latitude: 39.9075, longitude: 116.3972});
  await originalFixture(page);
  await page.emulateMedia({colorScheme: "light"});
  await page.goto("/");
  await expect(page).toHaveURL(/\/provider_page\/local-preview\/$/);
  expect(await page.evaluate(() => window.origin)).toBe("null");
  await expect(page.getByRole("link", {name: "返回联调页"})).toHaveCount(0);
  const frame = page.frameLocator("iframe[title='QQ音乐 · 音乐搭子原版']");
  await expect(frame.locator("html")).toHaveCSS("background-color", "rgb(39, 33, 57)");
  await expect(frame.locator("body")).toHaveCSS("color", "rgb(255, 255, 255)");
  await expect(frame.locator("body")).toHaveCSS("--current-cover", /\/imageproxy\/fixture-cover/);
  await expect(page.getByRole("status")).toBeHidden();
  const toggle = frame.getByRole("switch", {name: "音乐搭子"});
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await expect(toggle).toBeChecked();
  await expect(frame.getByText("测试事件")).toBeVisible();
  const direct = page.waitForRequest((request) => request.url().endsWith("/transport"));
  await frame.getByRole("button", {name: "日记点歌"}).click();
  expect((await direct).postDataJSON()).toMatchObject({account_id: "qq-test", song_id: 101, item: null});
  await page.setViewportSize({width: 393, height: 852});
  await expect(frame.locator(".ai_radio_reason")).toBeVisible();
  await page.getByRole("button", {name: "播放列表"}).click();
  await expect(frame.locator("body")).toHaveAttribute("data-panel", "queue");
  await expect(frame.locator(".ai_radio_reason")).toBeHidden();
  await page.getByRole("button", {name: "收起列表"}).click();
  await expect(frame.locator("body")).toHaveAttribute("data-panel", "player");
  for (const [start, end, panel] of [[330, 40, "chat"], [40, 330, "player"]] as const) {
    await frame.locator("body").evaluate((body, positions) => {
      const touch = (clientX: number) => new Touch({identifier: 1, target: body, clientX, clientY: 250});
      body.dispatchEvent(new TouchEvent("touchstart", {bubbles: true, touches: [touch(positions.start)]}));
      body.dispatchEvent(new TouchEvent("touchend", {bubbles: true, changedTouches: [touch(positions.end)]}));
    }, {start, end});
    await expect(frame.locator("body")).toHaveAttribute("data-panel", panel);
  }
  await page.setViewportSize({width: 1200, height: 900});
  await expect(frame.getByRole("list", {name: "待播列表"}).getByText("测试曲目 B")).toBeVisible();
  const chatInput = frame.getByRole("textbox", {name: "聊天消息"});
  await chatInput.fill("桥接聊天");
  const chatRequest = page.waitForRequest((entry) => entry.method() === "POST" && entry.url().endsWith("/chat/start"));
  await frame.getByRole("button", {name: "提交原版消息"}).click();
  const submitted: unknown = (await chatRequest).postDataJSON();
  expect(submitted).toMatchObject({account_id: "qq-test", message: "桥接聊天", new_session: true});
  await expect(frame.getByText("你好。说说今天想听的歌。")).toBeVisible();
  await expect(chatInput).toHaveValue("");
  const secondMessage = page.waitForRequest((r) => r.url().endsWith("/chat/start"));
  await chatInput.fill("换个心情");
  await chatInput.press("Enter");
  expect((await secondMessage).postDataJSON()).toMatchObject({message: "换个心情"});
  await expect(chatInput).toHaveValue("");
  const voiceResponse = page.waitForResponse((entry) => entry.request().method() === "POST" && entry.url().endsWith("/voice"));
  await frame.getByRole("button", {name: "选择晋一"}).click();
  expect(await (await voiceResponse).json()).toEqual({voice: "timbre_jinyi"});
  await expect(frame.getByText("timbre_jinyi")).toBeVisible();
  await frame.getByRole("button", {name: "查询北京天气"}).click();
  await expect(frame.getByText("北京 晴 18°C")).toBeVisible();
  await frame.getByRole("button", {name: "使用当前位置"}).click();
  await expect(page).toHaveURL(/\/musicbuddy\/location\/#return=/);
  expect(await page.evaluate(() => window.origin)).toBe("http://127.0.0.1:8896");
  await page.getByRole("button", {name: "允许浏览器获取位置"}).click();
  await expect(page).toHaveURL(/\/provider_page\/local-preview\/#mb-location=/);
  await expect(frame.getByRole("button", {name: "使用当前位置"})).toBeVisible();
  const located = page.waitForRequest((request) => request.url().endsWith("/weather"));
  await frame.getByRole("button", {name: "使用当前位置"}).click();
  expect((await located).postDataJSON()).toMatchObject({city: "", latitude: 39.91, longitude: 116.4});
  expect(await frame.locator("html").evaluate(() => window.origin)).toBe("null");
  await expect(page.getByRole("status")).toBeHidden();
  const playResponse = page.waitForResponse((entry) => entry.request().method() === "POST" && entry.url().endsWith("/transport"));
  await frame.getByRole("button", {name: "播放当前曲目"}).click();
  expect(await (await playResponse).json()).toMatchObject({playing: true});
  await page.reload();
  await expect(frame.getByRole("button", {name: "提交原版消息"})).toBeVisible();
  const savedVoice = await page.request.get("/provider_page/local-preview/state");
  expect(await savedVoice.json()).toMatchObject({selected_voice: "timbre_jinyi"});
  await page.route("**/state", async (route) => {
    const response = await route.fetch();
    const state = await response.json() as {queue: {current_id: number; tracks: Array<{cover: string}>}};
    state.queue.current_id = 2;
    const next = state.queue.tracks[1];
    if (!next) throw new Error("Expected an upcoming track");
    next.cover = "/imageproxy/next-cover?size=256&fmt=webp";
    await route.fulfill({response, json: state});
  });
  await expect(frame.locator("body")).toHaveCSS("--current-cover", /\/imageproxy\/next-cover/, {timeout: 9000});
});

test("in-app bridge keeps navigation and requests location outside the QQ sandbox", async ({page, context}) => {
  await context.grantPermissions(["geolocation"], {origin: "http://127.0.0.1:8896"});
  await context.setGeolocation({latitude: 22.543, longitude: 114.058});
  await originalFixture(page);
  await page.goto("/in-app");
  const host = page.frameLocator("#buddy");
  const original = host.frameLocator("#original");
  await expect(original.getByRole("button", {name: "使用当前位置"})).toBeVisible();
  const located = page.waitForRequest((request) => request.url().endsWith("/weather"));
  await original.getByRole("button", {name: "使用当前位置"}).click();
  expect((await located).postDataJSON()).toMatchObject({latitude: 22.54, longitude: 114.06});
  await expect(page).toHaveURL(/\/in-app$/);
  expect(context.pages()).toHaveLength(1);
  expect(await original.locator("html").evaluate(() => window.origin)).toBe("null");
});

test("player picker works as a mobile sheet and switches only the controlled queue", async ({page}) => {
  await originalFixture(page);
  await page.setViewportSize({width: 393, height: 852});
  await page.goto("/");
  const original = page.frameLocator("#original");
  const trigger = original.getByRole("button", {name: "切换播放器，当前：客厅 · 小爱音箱"});
  await trigger.click();
  const sheet = original.getByRole("dialog", {name: "选择播放器"});
  await expect(sheet).toBeVisible();
  await expect(page.getByRole("button", {name: "打开聊天"})).toBeHidden();
  await expect(page.getByRole("button", {name: "播放列表"})).toBeHidden();
  await expect(sheet.getByRole("radio", {name: /阳台/})).toBeDisabled();
  const chosen = page.waitForResponse((response) => response.url().endsWith("/player"));
  await sheet.getByRole("radio", {name: /卧室/}).click();
  expect(await (await chosen).json()).toMatchObject({selected_player: "bedroom", queue: {tracks: []}});
  await expect(sheet).not.toBeVisible();
  await expect(original.getByRole("button", {name: "切换播放器，当前：卧室 · 小爱音箱"})).toBeVisible();
  await page.reload();
  await expect(original.getByRole("button", {name: "切换播放器，当前：卧室 · 小爱音箱"})).toBeVisible();
});

test("configured city loads weather without touching browser location", async ({page, request}) => {
  await request.post("/fixture/weather-city", {data: {city: "深圳"}});
  await originalFixture(page);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "geolocation", {value: {
      getCurrentPosition: () => { throw new Error("Configured city must not request location"); },
    }});
  });
  const weather = page.waitForRequest((entry) => entry.url().endsWith("/weather"));
  await page.goto("/");
  expect((await weather).postDataJSON()).toMatchObject({city: "", account_id: "qq-test"});
  expect((await weather).postDataJSON()).not.toHaveProperty("latitude");
  await expect(page.frameLocator("#original").getByText("深圳 晴 18°C")).toBeVisible();
  await expect(page.getByRole("status")).toBeHidden();
  await expect(page).toHaveURL(/\/provider_page\/local-preview\/$/);
});

for (const width of [1280, 393]) {
  test(`disabled MusicBuddy locks the draft and restores it at width ${String(width)}`, async ({page}) => {
    await originalFixture(page);
    await page.setViewportSize({width, height: 852});
    await page.goto("/");
    const original = page.frameLocator("#original");
    if (width < 721) await page.getByRole("button", {name: "打开聊天"}).click();
    const input = original.getByRole("textbox", {name: "聊天消息"});
    await input.fill("保留这段草稿");
    await original.getByRole("switch", {name: "音乐搭子"}).click();
    await expect(input).toBeDisabled();
    await expect(input).toHaveAttribute("placeholder", "请先打开右上角的音乐搭子开关");
    await expect(original.getByText("请先打开右上角的音乐搭子开关", {exact: true})).toBeVisible();
    await expect(original.getByRole("button", {name: "提交原版消息"})).toBeDisabled();
    await original.getByRole("switch", {name: "音乐搭子"}).click();
    await expect(input).toBeEnabled();
    await expect(input).toHaveValue("保留这段草稿");
    await expect(original.getByRole("button", {name: "提交原版消息"})).toBeEnabled();
  });
}

for (const width of [1440, 393]) {
  test(`new dialog starts a fresh session and subsequent chat continues it at width ${String(width)}`, async ({page}) => {
    await originalFixture(page);
    await page.setViewportSize({width, height: 900});
    await page.goto("/");
    const original = page.frameLocator("#original");
    const input = original.getByRole("textbox", {name: "聊天消息"});
    await input.fill("旧对话");
    await input.press("Enter");
    await expect(original.getByText("你好。说说今天想听的歌。", {exact: true})).toBeVisible();
    const previousSession = await original.locator("#js_app").getAttribute("data-session");
    const fresh = page.waitForRequest((r) => r.url().endsWith("/chat/start"));
    await original.getByRole("button", {name: "开启新对话", exact: true}).click();
    expect((await fresh).postDataJSON()).toMatchObject({new_session: true, message: "推荐歌曲", intent: "plan_today"});
    await expect(original.getByText("你好。说说今天想听的歌。", {exact: true})).toBeVisible();
    await expect(original.locator("#js_app")).not.toHaveAttribute("data-session", previousSession ?? "");
    const currentSession = await original.locator("#js_app").getAttribute("data-session");
    const next = page.waitForRequest((r) => r.url().endsWith("/chat/start"));
    await input.fill("继续这个新对话");
    await input.press("Enter");
    expect((await next).postDataJSON()).toMatchObject({new_session: false, message: "继续这个新对话"});
    await expect(original.getByText(/收到。这是/)).toBeVisible();
    await expect(original.locator("#js_app")).toHaveAttribute("data-session", currentSession ?? "");
    await expect(page.getByRole("status")).toBeHidden();
  });
}

test("scene selection persists and issues one new recommendation with the selected scene", async ({page}) => {
  await originalFixture(page);
  const scenes: unknown[]=[];
  page.on("request", request=>{if(request.method()==="POST" && request.url().endsWith("/scene"))scenes.push(request.postDataJSON());});
  await page.goto("/");
  const original=page.frameLocator("#original");
  const chat=page.waitForRequest(r=>r.url().endsWith("/chat/start"));
  await original.getByRole("button",{name:"工作场景",exact:true}).click();
  expect((await chat).postDataJSON()).toMatchObject({scene:"work",intent:"plan_today",new_session:true});
  await expect(original.locator("#js_app")).toHaveAttribute("data-scene","work");
  expect(scenes).toEqual([{scene:"work"}]);
  await page.reload();
  await expect(original.locator("#js_app")).toHaveAttribute("data-scene","work");
});

for (const width of [320, 393]) {
  test(`short mobile view separates narration, device and playback at ${String(width)}`, async ({page}) => {
    await originalFixture(page);
    await page.setViewportSize({width, height: 450});
    await page.goto("/");
    const original = page.frameLocator("#original");
    await expect(original.locator(".ai_radio_reason")).toBeVisible();
    const reason = await original.locator(".ai_radio_reason").boundingBox();
    const device = await original.locator("#mb-player-selector").boundingBox();
    const player = await original.locator(".ai_radio_player").boundingBox();
    if (!reason || !device || !player) throw new Error("Expected visible mobile controls");
    expect(reason.y + reason.height + 8).toBeLessThanOrEqual(device.y);
    expect(device.y + device.height + 6).toBeLessThanOrEqual(player.y);
    expect(Math.abs(reason.x - device.x)).toBeLessThan(1);
    expect(Math.abs(device.x - player.x)).toBeLessThan(1);
  });
}

test("embedded view reserves the measured MA dock without extra list scrolling space", async ({page}) => {
  await originalFixture(page);
  await page.setViewportSize({width: 393, height: 852});
  await page.route("**/layout-fixture", route => route.fulfill({contentType: "text/html", body: `
    <style>
      :root {--bottom-bars-height:170px;--mobile-dock-rim:4px;--mobile-page-clearance:240px}
      body {margin:0}
      .content-section {box-sizing:border-box;height:100dvh;padding-bottom:240px}
      iframe {height:100%;width:100%;border:0}
    </style>
    <div class="content-section content-section--mobile"><iframe id="buddy"
      src="/assets/musicbuddy/connected.html#/provider_page/local-preview/"
      sandbox="allow-scripts allow-same-origin"></iframe></div>
    <div id="unrelated" class="content-section content-section--mobile"></div>
  `}));
  await page.goto("/layout-fixture");
  await expect(page.locator("#buddy")).toHaveClass("mb-in-app-frame");
  await expect(page.locator(".content-section").first()).toHaveCSS("padding-bottom", "174px");
  await expect(page.locator("#buddy")).toHaveCSS("height", "678px");
  await expect(page.locator("#unrelated")).toHaveCSS("padding-bottom", "240px");
  await page.evaluate(() => { document.documentElement.style.setProperty("--bottom-bars-height", "210px"); });
  await expect(page.locator("#buddy")).toHaveCSS("height", "638px");
});

test("location helper rejects external return addresses and reports denied permission", async ({page}) => {
  await page.goto("/musicbuddy/location/#return=" + encodeURIComponent("https://example.com/"));
  await expect(page.getByRole("button", {name: "允许浏览器获取位置"})).toBeDisabled();
  await page.addInitScript(() => {
    Object.defineProperty(navigator.geolocation, "getCurrentPosition", {value: (_success: unknown, error: (value: {code: number}) => void) => { error({code: 1}); }});
  });
  await page.goto("about:blank");
  await page.goto("/musicbuddy/location/#return=" + encodeURIComponent("/provider_page/local-preview/"));
  await page.getByRole("button", {name: "允许浏览器获取位置"}).click();
  await expect(page.getByRole("status")).toContainText("浏览器未允许定位");
  await expect(page).toHaveURL(/\/musicbuddy\/location\//);
});

test("green links keep each message's ID and type instead of reusing a global title", async ({page}) => {
  await originalFixture(page);
  await page.goto("/");
  const original = page.frameLocator("#original");
  for (const [name, expected] of [
    ["旧消息同名歌曲", {song_id: 77, song_type: 0}],
    ["新消息同名歌曲", {song_id: 88, song_type: 1}],
    ["无ID的当前歌曲", {song_id: null, title: "《测试曲目 A》"}],
  ] as const) {
    const request = page.waitForRequest(r => r.url().endsWith("/transport"));
    await original.getByRole("button", {name, exact: true}).click();
    expect((await request).postDataJSON()).toMatchObject(expected);
  }
});

for (const width of [1440, 393]) {
  test(`cover opens MA's selected player at width ${String(width)}`, async ({page, context}) => {
    await originalFixture(page);
    await page.setViewportSize({width, height: 852});
    await page.goto("/in-app#/qqmusic-musicbuddy");
    await page.frameLocator("#buddy").frameLocator("#original").getByRole("button", {name: "专辑封面"}).click();
    await expect(page).toHaveURL(/\/in-app#\/qqmusic-musicbuddy\?player=speaker&showFullscreenPlayer=1$/);
    expect(context.pages()).toHaveLength(1);
  });
}

test("favorites load selected, persist a toggle, and roll back failed writes", async ({page}) => {
  let liked = true, fail = false;
  await page.route("**/favorites", async r => {
    const body = r.request().postDataJSON() as {favorite?: boolean; songs: unknown[]};
    if (typeof body.favorite === "boolean") {
      if (fail) { await r.fulfill({status: 400, json: {error: "QQ 收藏更新失败"}, headers: {"Access-Control-Allow-Origin": "*"}}); return; }
      liked = body.favorite;
    }
    await r.fulfill({json: {state: body.songs.map(() => liked)}, headers: {"Access-Control-Allow-Origin": "*"}});
  });
  await originalFixture(page);
  await page.goto("/");
  const heart = page.frameLocator("#original").getByRole("button", {name: "测试收藏"});
  await expect(heart).toHaveAttribute("aria-pressed", "true");
  await heart.click();
  await expect(heart).toHaveAttribute("aria-pressed", "false");
  await page.reload();
  await expect(heart).toHaveAttribute("aria-pressed", "false");
  fail = true;
  await heart.click();
  await expect(page.getByRole("status")).toContainText("QQ 收藏更新失败");
  await expect(heart).toHaveAttribute("aria-pressed", "false");
});

const fixtureRuntime = `
  const finishReply = async (service, reply) => {
    let text = reply.data.respMsg.text, cursor = 0;
    while (!reply.data.respMsg.isLastChunk) {
      const [poll] = await service.request({module:'music.aiAssistant.AiAssistantCtrlCenter',method:'PollMessageChunk',param:{msgID:reply.data.respMsg.msgId,lastChunkIdx:cursor}});
      if (poll.code !== 0) throw Error(poll.msg);
      for(const chunk of poll.data.respMsg) { text += chunk.text; cursor = chunk.chunkIdx;
        if(chunk.isLastChunk) return text; }
      await new Promise(resolve=>setTimeout(resolve,20));
    }
    return text;
  };
  const factories = {};
  const require = (id) => {
    const exports = {};
    factories[id](null, exports, require);
    return exports;
  };
  window.React = {createElement: (component) => component};
  window.ReactDOM = {createRoot: (root) => ({render: (component) => component(root)})};
  window.webpackJsonp = {push: ([, modules, run]) => {
    Object.assign(factories, modules);
    run?.forEach(([id]) => require(id));
  }};
  require.e = async (id) => {
    if (id !== 24) return;
    window.webpackJsonp.push([[24], {0: (_, exports) => { exports.createElement = (_, props) => props; }, 489: (_, exports) => { exports.q = {getUin: () => ""}; }, 491: (_, exports) => { exports.a = {}; }, 496: () => {}, 572: () => {}, 623: (_, exports, viewRequire) => {
      exports.default = (root) => {
        root.innerHTML = '<button>提交原版消息</button><button>选择晋一</button><button>查询北京天气</button><button>使用当前位置</button><button>播放当前曲目</button><ul aria-label="待播列表"></ul><p></p><output></output><aside></aside><div class="ai_radio_top_actions"></div><div class="ai_radio_player"><div class="ai_radio_track"><div>测试曲目</div><div class="ai_radio_controls"></div></div></div><section class="ai_radio_reason" aria-hidden="false">测试解说</section><div id="story"></div><button id="diary">日记点歌</button>';
        const [chat, voice, weather, location, play] = root.querySelectorAll('button');
        const form = document.createElement("form");
        form.className = "ai_radio_dialog_input";
        const input = document.createElement("input");
        input.setAttribute("aria-label", "聊天消息");
        chat.type = "submit";
        chat.className = "ai_radio_dialog_send";
        chat.replaceWith(form);
        form.append(input, chat);
        const native = require(572).a;
        const facade = require(491).a;
        const cover = document.createElement('button'); cover.textContent = '专辑封面';
        cover.className = 'ai_radio_cover_button'; root.append(cover);
        cover.onclick = () => facade.showSingleSongWindow({open:1});
        const props = viewRequire(0).createElement('div',{onPlayDialogSong:()=>{throw Error('Song selection must not send another chat');}});
        for(const [name, binding] of [
          ['旧消息同名歌曲',{songTitle:'《同名歌曲》',queueItem:{songId:77,songType:0}}],
          ['新消息同名歌曲',{songTitle:'《同名歌曲》',queueItem:{songId:88,songType:1}}],
          ['无ID的当前歌曲',{songTitle:'《测试曲目 A》'}]
        ]) {
          const button=document.createElement('button');button.textContent=name;root.append(button);
          button.onclick=()=>props.onPlayDialogSong(binding);
        }
        const heart = document.createElement('button');heart.textContent='测试收藏';root.append(heart);
        facade.querySongsILikeState([{id:1,type:-1}],({data})=>{if(data)heart.setAttribute('aria-pressed',String(data.state[0]));});
        heart.onclick=()=>native({cmd:'AIRadioUpdate',params:{cmd:5,songId:1,type:-1,favorite:heart.getAttribute('aria-pressed')!=='true'},callback:data=>heart.setAttribute('aria-pressed',String(data.favorite))});
        if (viewRequire(489).q.getUin()) {
          const service = new (require(496).a)();
          service.request({module:"music.modio.ModioCompanion", method:"GetCompanionStory"})
            .then(([reply]) => { root.querySelector("#story").textContent = reply.data.stories[0].title; });
          root.querySelector("#diary").onclick = async () => {
            const [reply] = await service.request({module:"music.modio.ModioCompanion", method:"GetCompanionSongHistory"});
            native({cmd:"AIRadioUpdate", params: {cmd: 1, type: 0, songId: reply.data.recentSongs[0].songId}});
          };
        }
        require(491).a.onAIRadioUpdate(() => {});
        native({cmd: 'AIRadioUpdate', params: {cmd: 3}, callback: ({songList,setting}) => {
          root.dataset.scene = setting.currentSceneId;
          play.onclick = () => native({cmd: 'AIRadioUpdate', params: {cmd: 1, songId: songList[0].id, type: songList[0].type}});
          for (const song of songList) {
            const row = document.createElement('li');
            row.textContent = song.name;
            root.querySelector('ul').append(row);
          }
        }});
        let sessionID = "";
        const create = document.createElement("button");
        create.textContent = "开启新对话";
        root.querySelector(".ai_radio_top_actions").append(create);
        create.onclick = async () => {
          const service = new (require(496).a)();
          const [reply] = await service.request({module: 'music.aiAssistant.AiAssistantCtrlCenter',
            method: 'AiAssist', param: {sessionID: "", userMsgText: "推荐歌曲", hintPayload: '{"intent":"plan_today"}'}});
          sessionID = reply.data.sessionID;
          root.dataset.session = sessionID;
          root.querySelector('p').textContent = await finishReply(service, reply);
        };
        const sceneButton = document.createElement("button");
        sceneButton.textContent = "工作场景";
        root.querySelector(".ai_radio_top_actions").append(sceneButton);
        sceneButton.onclick = () => native({cmd:"AIRadioUpdate", params:{cmd:2,setting:{currentSceneId:"work"}}, callback:async ({setting})=>{
          root.dataset.scene = setting.currentSceneId;
          native({cmd:"AIRadioUpdate",params:{cmd:2,scene:{scene_mode:"work"}}});
          const service = new (require(496).a)();
          const [reply] = await service.request({module:'music.aiAssistant.AiAssistantCtrlCenter',method:'AiAssist',param:{sessionID:"",userMsgText:"推荐歌曲",hintPayload:'{"scene_mode":"work","intent":"plan_today"}'}});
          sessionID=reply.data.sessionID;
          root.querySelector('p').textContent=await finishReply(service, reply);
        }});
        form.onsubmit = async (event) => {
          event.preventDefault();
          if (event.submitter !== chat || !input.value.trim()) return;
          const text = input.value;
          input.value = "";
          const service = new (require(496).a)();
          const [reply] = await service.request({module: 'music.aiAssistant.AiAssistantCtrlCenter',
            method: 'AiAssist', param: {userMsgText: text, sessionID}});
          sessionID = reply.data.sessionID;
          root.dataset.session = sessionID;
          root.querySelector('p').textContent = await finishReply(service, reply);
        };
        voice.onclick = () => native({cmd: 'AIRadioUpdate', params: {cmd: 2, timbre: 'timbre_jinyi'},
          callback: (result) => { root.querySelector('output').textContent = result.timbre; }});
        const lookupWeather = async (city) => {
          const service = new (require(496).a)();
          const [reply] = await service.request({module: 'music.modio.ModioWeather',
            method: 'GetWeather', param: {CityName: city}});
          const {AreaName, Phenomena, Temperature} = reply.data;
          root.querySelector('aside').textContent = AreaName + ' ' + Phenomena + ' ' + Temperature + '°C';
        };
        weather.onclick = () => lookupWeather('北京');
        location.onclick = () => lookupWeather('');
        root.dataset.weatherAuthorized = window.localStorage.getItem("ai_radio_weather_authorized") || "0";
        if (root.dataset.weatherAuthorized === "1") void lookupWeather('');
      };
    }}]);
  };
  document.addEventListener("musicbuddy:modules", () => require.e(24));`;

import {expect, test} from "@playwright/test";

test.beforeEach(async ({request}) => {
  expect((await request.post("/provider_page/local-preview/reset", {data: {}})).ok()).toBeTruthy();
});

test("shows the original view with its queue, chat, voice and device location", async ({page, context}) => {
  await context.grantPermissions(["geolocation"], {origin: "http://127.0.0.1:8896"});
  await context.setGeolocation({latitude: 39.9075, longitude: 116.3972});
  await page.route(/^https:\/\/(?:y\.qq\.com|music-file6\.y\.qq\.com)\//, async (route) => {
    const file = new URL(route.request().url()).pathname.split("/").at(-1);
    if (file?.endsWith(".css")) {
      await route.fulfill({contentType: "text/css", body: ""});
      return;
    }
    let body = "";
    if (file?.startsWith("runtime.")) body = fixtureRuntime;
    await route.fulfill({
      contentType: "application/javascript",
      body,
    });
  });
  await page.emulateMedia({colorScheme: "light"});
  await page.goto("/");
  await expect(page).toHaveURL(/\/qqmusic-musicbuddy\/view#\/provider_page\/local-preview\/$/);
  await expect(page.getByRole("link", {name: "返回联调页"})).toHaveCount(0);
  const frame = page.frameLocator("iframe[title='QQ 音乐搭子原版']");
  await expect(frame.locator("html")).toHaveCSS("background-color", "rgb(39, 33, 57)");
  await expect(frame.locator("body")).toHaveCSS("color", "rgb(255, 255, 255)");
  await expect(frame.locator("body")).toHaveCSS("--current-cover", /\/imageproxy\/fixture-cover/);
  await expect(page.getByRole("status")).toBeHidden();
  await expect(frame.getByRole("list", {name: "待播列表"}).getByText("测试曲目 B")).toBeVisible();
  const chatRequest = page.waitForRequest((entry) => entry.method() === "POST" && entry.url().endsWith("/chat"));
  await frame.getByRole("button", {name: "提交原版消息"}).click();
  const submitted: unknown = (await chatRequest).postDataJSON();
  expect(submitted).toMatchObject({account_id: "qq-test", message: "桥接聊天", new_session: true});
  await expect(frame.getByText("你好。说说今天想听的歌。")).toBeVisible();
  const voiceResponse = page.waitForResponse((entry) => entry.request().method() === "POST" && entry.url().endsWith("/voice"));
  await frame.getByRole("button", {name: "选择晋一"}).click();
  expect(await (await voiceResponse).json()).toEqual({voice: "timbre_jinyi"});
  await expect(frame.getByText("timbre_jinyi")).toBeVisible();
  await frame.getByRole("button", {name: "查询北京天气"}).click();
  await expect(frame.getByText("北京 晴 18°C")).toBeVisible();
  const locationRequest = page.waitForRequest((entry) => entry.method() === "POST" && entry.url().endsWith("/weather"));
  await frame.getByRole("button", {name: "使用当前位置"}).click();
  const locationBody: unknown = (await locationRequest).postDataJSON();
  expect(locationBody).toMatchObject({city: "", latitude: 39.91, longitude: 116.4});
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

const fixtureRuntime = `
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
    window.webpackJsonp.push([[24], {491: (_, exports) => { exports.a = {}; }, 496: () => {}, 572: () => {}, 623: (_, exports) => {
      exports.default = (root) => {
        root.innerHTML = '<button>提交原版消息</button><button>选择晋一</button><button>查询北京天气</button><button>使用当前位置</button><button>播放当前曲目</button><ul aria-label="待播列表"></ul><p></p><output></output><aside></aside>';
        const [chat, voice, weather, location, play] = root.querySelectorAll('button');
        const native = require(572).a;
        require(491).a.onAIRadioUpdate(() => {});
        native({cmd: 'AIRadioUpdate', params: {cmd: 3}, callback: ({songList}) => {
          play.onclick = () => native({cmd: 'AIRadioUpdate', params: {cmd: 1, songId: songList[0].id, type: songList[0].type}});
          for (const song of songList) {
            const row = document.createElement('li');
            row.textContent = song.name;
            root.querySelector('ul').append(row);
          }
        }});
        chat.onclick = async () => {
          const service = new (require(496).a)();
          const [reply] = await service.request({module: 'music.aiAssistant.AiAssistantCtrlCenter',
            method: 'AiAssist', param: {userMsgText: '桥接聊天'}});
          root.querySelector('p').textContent = reply.data.respMsg.text;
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
      };
    }}]);
  };`;

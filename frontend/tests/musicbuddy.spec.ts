import {expect, test} from "@playwright/test";

test.beforeEach(async ({request}) => {
  expect((await request.post("/provider_page/local-preview/reset", {data: {}})).ok()).toBeTruthy();
});

test("shows the original dark view directly and bridges its chat and voice controls", async ({page}) => {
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
  await expect(page).toHaveURL(/\/provider_page\/local-preview\/$/);
  await expect(page.getByRole("link", {name: "返回联调页"})).toHaveCount(0);
  const frame = page.frameLocator("iframe[title='QQ 音乐搭子原版']");
  await expect(frame.locator("html")).toHaveCSS("background-color", "rgb(39, 33, 57)");
  await expect(frame.locator("body")).toHaveCSS("color", "rgb(255, 255, 255)");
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
  await page.reload();
  await expect(frame.getByRole("button", {name: "提交原版消息"})).toBeVisible();
  const savedVoice = await page.request.get("/provider_page/local-preview/state");
  expect(await savedVoice.json()).toMatchObject({selected_voice: "timbre_jinyi"});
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
    window.webpackJsonp.push([[24], {496: () => {}, 572: () => {}, 623: (_, exports) => {
      exports.default = (root) => {
        root.innerHTML = '<button>提交原版消息</button><button>选择晋一</button><ul aria-label="待播列表"></ul><p></p><output></output>';
        const [chat, voice] = root.querySelectorAll('button');
        const native = require(572).a;
        native({cmd: 'AIRadioUpdate', params: {cmd: 3}, callback: ({songList}) => {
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
      };
    }}]);
  };`;

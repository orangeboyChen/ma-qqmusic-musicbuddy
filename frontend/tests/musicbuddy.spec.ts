import {expect, test} from "@playwright/test";

test.beforeEach(async ({request}) => {
  expect((await request.post("/provider_page/local-preview/reset", {data: {}})).ok()).toBeTruthy();
});

test("bridges a fixture QQ component to the authenticated chat and voice routes", async ({page}) => {
  await page.route("https://y.qq.com/**", async (route) => {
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
  await page.goto("/");
  await page.getByRole("link", {name: "打开 QQ 音乐原版"}).click();
  await expect(page).toHaveURL(/\/provider_page\/local-preview\/original$/);
  const frame = page.frameLocator("iframe[title='QQ 音乐搭子原版']");
  const chatRequest = page.waitForRequest((entry) => entry.method() === "POST" && entry.url().endsWith("/chat"));
  await frame.getByRole("button", {name: "提交原版消息"}).click();
  const submitted: unknown = (await chatRequest).postDataJSON();
  expect(submitted).toMatchObject({account_id: "qq-test", message: "桥接聊天", new_session: true});
  await expect(frame.getByText("你好。说说今天想听的歌。")).toBeVisible();
  const voiceResponse = page.waitForResponse((entry) => entry.request().method() === "POST" && entry.url().endsWith("/voice"));
  await frame.getByRole("button", {name: "选择晋一"}).click();
  expect(await (await voiceResponse).json()).toEqual({voice: "fixture_jinyi"});
  await expect(frame.getByText("fixture_jinyi")).toBeVisible();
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
        root.innerHTML = '<button>提交原版消息</button><button>选择晋一</button><p></p><output></output>';
        const [chat, voice] = root.querySelectorAll('button');
        chat.onclick = async () => {
          const service = new (require(496).a)();
          const [reply] = await service.request({module: 'music.aiAssistant.AiAssistantCtrlCenter',
            method: 'AiAssist', param: {userMsgText: '桥接聊天'}});
          root.querySelector('p').textContent = reply.data.respMsg.text;
        };
        voice.onclick = () => require(572).a({cmd: 'AIRadioUpdate', params: {cmd: 2, timbre: 'fixture_jinyi'},
          callback: (result) => { root.querySelector('output').textContent = result.timbre; }});
      };
    }}]);
  };`;

test("chat stays in the same session and queues recommendations with the chosen voice", async ({page}) => {
  await page.goto("/");
  await expect(page.getByRole("note")).toContainText("模拟");
  const message = page.getByRole("textbox", {name: "想听什么？"});
  const send = page.getByRole("button", {name: "发送"});
  await expect(send).toBeEnabled();

  await message.fill("你好");
  await send.click();
  await expect(page.getByText("你好。说说今天想听的歌。")).toBeVisible();
  await expect(page.getByRole("heading", {name: "最新推荐"})).toBeHidden();

  await message.fill("安静的钢琴");
  await send.click();
  await expect(page.getByText("测试曲目 A")).toBeVisible();
  await expect(page.getByText("测试曲目 B")).toBeVisible();
  await page.getByLabel("语音音色").selectOption({label: "晋一"});
  await expect(page.getByLabel("语音音色")).toHaveValue("fixture_jinyi");
  const request = page.waitForRequest((entry) => entry.url().endsWith("/queue"));
  const enqueue = page.getByRole("button", {name: "加入下一首"});
  await enqueue.click();
  const body: unknown = (await request).postDataJSON();
  expect(body).toMatchObject({queue_id: "speaker", timbre: "fixture_jinyi"});
  await expect(page.getByRole("status")).toHaveText("已加入 2 首歌和 2 段原版播报。");
  await expect(enqueue).toBeDisabled();

  await page.getByRole("button", {name: "新对话"}).click();
  await expect(page.getByText("测试曲目 A")).toBeHidden();
  await expect(page.getByText("你好。说说今天想听的歌。")).toBeHidden();
});

test("preserves the user's input when MusicBuddy rejects a message", async ({page}) => {
  await page.route("**/chat", async (route) => {
    if (route.request().method() === "OPTIONS") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 400,
      headers: {"Access-Control-Allow-Origin": "*"},
      json: {error: "模拟服务拒绝"},
    });
  });
  await page.goto("/");
  const message = page.getByRole("textbox", {name: "想听什么？"});
  await message.fill("重试这条消息");
  await page.getByRole("button", {name: "发送"}).click();
  await expect(page.getByRole("status")).toHaveText("模拟服务拒绝");
  await expect(message).toHaveValue("重试这条消息");
});

import {expect, test} from "@playwright/test";

test("opens the official frame on its own origin from the sandboxed provider page", async ({page}) => {
  const official = "https://i2.y.qq.com/n3/wk_v20/entry/index/ai_radio";
  await page.route(official, async (route) => {
    await route.fulfill({
      contentType: "text/html; charset=utf-8",
      body: `<p>等待加载</p><script>localStorage.setItem("fixture", "ready");
        document.querySelector("p").textContent = "原版页面已加载";</script>`,
    });
  });
  await page.goto("/");
  await page.getByRole("link", {name: "打开 QQ 音乐原版"}).click();
  await expect(page).toHaveURL(/\/qqmusic-musicbuddy\/original$/);
  const frame = page.locator("iframe[title='QQ 音乐搭子原版']");
  await expect(frame).toHaveAttribute("src", official);
  await expect(frame.contentFrame().getByText("原版页面已加载")).toBeVisible();
});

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

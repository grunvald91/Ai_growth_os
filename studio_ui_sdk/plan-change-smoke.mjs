// Browser smoke for the real dispatcher and pinned UI SDK plan-confirmation card.
// Self-contained HTML fixture: no authenticated server, no companies, no writes.
import assert from "node:assert/strict";
import {createServer} from "node:http";
import {readFile} from "node:fs/promises";
import {resolve} from "node:path";
import {chromium} from "playwright";

const dispatcher = await Promise.all([readFile(resolve("../app/api/assets/studio-network.js")), readFile(resolve("../app/api/dispatcher_assets/dispatcher.js"))]).then(([network, source]) => Buffer.concat([network, Buffer.from("\n"), source]));
const sdk = await readFile(resolve("../app/api/dispatcher_assets/ui-sdk-pilot.bundle.js"));
const css = await readFile(resolve("../app/api/dispatcher_assets/dispatcher.css"));
const calls = [];
const state = {conversation_id:'fixture-plan-thread',storage_scope:'fixture-account',
  messages: [
    {id:"task-created", seq:1, role:"assistant", text:"Запустил задание.",
     blocks:[{type:"task", task_id:"task-1", title:"Подготовить статью",
       status:"queued", href:"/studio/products/demo/tasks/task-1"}]},
    {id:"task-outcome", seq:2, role:"assistant", text:"Задание завершено.",
     task_result:{task_id:"task-1", status:"completed"},
     blocks:[{type:"text",text:"Задание завершено."}]},
    {id:"failure-outcome", seq:4, role:"assistant", text:"Ошибка генерации.",
     task_result:{task_id:"task-2", status:"failed"},
     blocks:[{type:"text",text:"Ошибка генерации."}]},
    {id:"task-2-created", seq:3, role:"assistant", text:"Запустил задание.",
     blocks:[{type:"task", task_id:"task-2", title:"Подготовить видео",
       status:"running", href:"/studio/products/demo/tasks/task-2"}]},
    {
    id: "assistant-1", seq: 5, role: "assistant", text: "Подтвердите изменения.",
    blocks: [
      {type: "text", text: "Подтвердите изменения."},
      {type: "confirm", confirmation_id: "preview-1", title: "Изменить пакет?",
       details: ["Запись пока не выполнена."], state: "pending", revision: 0,
       paid: false, confirm_label: "Сохранить изменения", cancel_label: "Отмена",
       change_preview: {rows: [{label: "Тема", before: "Старая тема",
         after: "Как клиенту записаться <script>alert(1)</script>"}]}}
    ]
  }], hints: []
};
function html() {
  return `<!doctype html><html lang="ru"><head><meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <link rel="stylesheet" href="/dispatcher.css"></head><body>
  <section class="dp-home" data-api="/fake" data-voice-url="">
    <div id="dp-feed" class="dp-feed"></div><div id="dp-chips"></div>
    <form id="dp-form"><textarea id="dp-input"></textarea>
      <button id="dp-send" type="submit">Отправить</button></form>
    <button id="dp-new" type="button">Новая тема</button>
    <button id="dp-mic" type="button" hidden>Голос</button>
    <div id="dp-live" hidden><span id="dp-live-label"></span><p id="dp-live-text"></p></div>
    <p id="dp-voice-note" hidden></p>
  </section>
  <script type="application/json" id="dp-state">${JSON.stringify(state).replace(/</g, "\\u003c")}</script>
  <script src="/dispatcher.js"></script></body></html>`;
}
const server = createServer(async (request, response) => {
  if (request.url.startsWith("/fake/confirm")) {
    let body = "";
    for await (const part of request) body += part;
    calls.push(JSON.parse(body));
    response.writeHead(200, {"content-type": "application/json"});
    response.end('{"messages":[],"hints":[]}');
    return;
  }
  let type = "text/html", data = html();
  if (request.url.startsWith("/dispatcher.js")) {type = "application/javascript"; data = dispatcher;}
  if (request.url.startsWith("/dispatcher.css")) {type = "text/css"; data = css;}
  if (request.url.startsWith("/studio/assets/ui-sdk-pilot.bundle.js")) {
    type = "application/javascript"; data = sdk;
  }
  response.writeHead(200, {"content-type": type});
  response.end(data);
});
await new Promise((ok, fail) => {server.once("error", fail);server.listen(0, "127.0.0.1", ok);});
const browser = await chromium.launch({
  headless: true, executablePath: process.env.SERVGO_CHROME_PATH || "/usr/bin/google-chrome"
});
try {
  for (const width of [390, 1280]) {
    const callsBefore = calls.length;
    const url = `http://127.0.0.1:${server.address().port}/`;
    const page = await browser.newPage({viewport: {width, height: 820}});
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.goto(url, {waitUntil: "networkidle"});
    await page.waitForFunction(() => customElements.get("ui-collapsible") !== undefined);
    assert.equal(await page.locator('[data-task-id="task-1"] .dp-task-status').innerText(), "Готово");
    assert.equal(await page.locator('[data-task-id="task-2"] .dp-task-status').innerText(), "Ошибка");
    assert.match(await page.locator('[data-task-id="task-1"] .sg-resource-description').textContent(), /Последний результат: Готово/);
    assert.match(await page.locator('[data-task-id="task-2"] .sg-resource-description').textContent(), /Последний результат: Ошибка/);
    const section = page.locator(".dp-plan-change-collapsible");
    assert.equal(await section.count(), 1);
    const preview = page.locator(".dp-plan-change-after");
    assert.match(await preview.innerText(), /Как клиенту записаться/);
    assert.equal(await page.locator(".dp-plan-change-preview script").count(), 0);
    assert.equal(calls.length, callsBefore, "rendering a card must never submit");
    const trigger = section.locator("ui-collapsible-trigger button");
    await trigger.click();
    assert.equal(await section.locator("ui-collapsible-panel").isVisible(), false);
    await trigger.click();
    assert.equal(await preview.isVisible(), true);
    await page.getByRole("button", {name:"Сохранить изменения"}).click();
    assert.equal(calls.length, callsBefore + 1);
    assert.equal(calls.at(-1).confirmation_id, "preview-1");
    assert.equal(calls.at(-1).accept, true);
    assert.deepEqual(errors, []);
    await page.screenshot({path:`../studio-plan-chat-${width}.png`,fullPage:true});
    await page.close();
    const legacy = await browser.newPage({viewport: {width,height:820}});
    await legacy.goto(url + "?ui_sdk=0", {waitUntil: "networkidle"});
    assert.equal(await legacy.locator("ui-collapsible").count(), 0);
    assert.match(await legacy.locator(".dp-plan-change-after").innerText(), /Как клиенту записаться/);
    await legacy.close();
  }
  console.log("Dispatcher plan change: SDK, desktop/mobile, preview, confirmation, XSS and legacy fallback OK");
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}

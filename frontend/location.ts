// This top-level, local page only requests device permission and returns rounded coordinates.
const button = document.querySelector("button");
export {};

const notice = document.querySelector("[role=status]");
const back = document.querySelector("a");
const returnPath = new URLSearchParams(window.location.hash.slice(1)).get("return") ?? "";
if (!(button instanceof HTMLButtonElement) || !(notice instanceof HTMLElement) || !(back instanceof HTMLAnchorElement)) {
  throw new Error("Missing location permission controls");
}
const valid = /^\/provider_page\/[A-Za-z0-9_-]+\/$/.test(returnPath);
if (valid) back.href = returnPath;
else {
  button.disabled = true;
  notice.textContent = "请从音乐搭子的原版天气面板重新发起定位。";
}
button.onclick = () => {
  if (!valid || !window.isSecureContext || !("geolocation" in navigator)) {
    notice.textContent = "请通过 HTTPS 打开 MA 后重试。";
    return;
  }
  button.disabled = true;
  notice.textContent = "请在浏览器提示中允许定位。";
  navigator.geolocation.getCurrentPosition(({coords}) => {
    const rounded = [coords.latitude.toFixed(2), coords.longitude.toFixed(2)].join(",");
    window.location.replace(returnPath + "#mb-location=" + encodeURIComponent(rounded));
  }, (error) => {
    button.disabled = false;
    notice.textContent = error.code === 1
      ? "浏览器未允许定位。请在此网站权限中允许位置访问后重试，或返回手动选择城市。"
      : "暂时无法获取位置，请重试，或返回手动选择城市。";
  }, {enableHighAccuracy: false, maximumAge: 300000, timeout: 10000});
};

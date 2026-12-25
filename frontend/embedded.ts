// Fit the local trusted bridge to MA's measured dock rather than its list-page
// scrolling clearance. The QQ child remains isolated and cannot reach this DOM.
export function fitEmbeddedView() {
  const frame = window.frameElement;
  if (!frame || frame.tagName !== "IFRAME" ||
      !frame.getAttribute("src")?.startsWith("/assets/musicbuddy/connected.html#") ||
      !frame.parentElement?.classList.contains("content-section")) return;
  frame.classList.add("mb-in-app-frame");
  const document = frame.ownerDocument;
  if (document.getElementById("mb-in-app-layout")) return;
  const style = document.createElement("style");
  style.id = "mb-in-app-layout";
  style.textContent = `
    .content-section:has(> iframe.mb-in-app-frame) {
      display: flex; flex-direction: column; overflow: hidden; padding-bottom: 0 !important;
    }
    .content-section--mobile:has(> iframe.mb-in-app-frame) {
      padding-bottom: calc(
        var(--bottom-bars-height, var(--mobile-page-clearance, 0px)) +
        var(--mobile-dock-rim, 0px) + var(--bottom-banner-height, 0px)
      ) !important;
    }
    iframe.mb-in-app-frame {
      display: block; flex: 1; min-height: 0; width: 100%; height: 100%; border: 0;
    }
  `;
  document.head.append(style);
}

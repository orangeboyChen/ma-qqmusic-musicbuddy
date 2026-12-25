// Lock the original form without discarding its React-owned draft or sending state.
export function bindChatAvailability(root: HTMLElement, enabled: () => boolean) {
  const original = new WeakMap<HTMLInputElement | HTMLTextAreaElement, {placeholder: string; disabled: boolean}>();
  function refresh() {
    for (const form of Array.from(root.querySelectorAll<HTMLFormElement>("form.ai_radio_dialog_input"))) {
      const locked = !enabled();
      if (form.classList.contains("mb-chat-disabled") !== locked) form.classList.toggle("mb-chat-disabled", locked);
      if (form.getAttribute("aria-disabled") !== String(locked)) form.setAttribute("aria-disabled", String(locked));
      let hint = form.querySelector<HTMLElement>(".mb-chat-lock");
      if (!hint) {
        hint = document.createElement("span");
        hint.className = "mb-chat-lock";
        hint.setAttribute("aria-hidden", "true");
        hint.textContent = "请先打开右上角的音乐搭子开关";
        form.append(hint);
      }
      for (const field of Array.from(form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input,textarea"))) {
        if (locked) {
          if (!original.has(field)) original.set(field, {placeholder: field.placeholder, disabled: field.disabled});
          if (!field.disabled) field.disabled = true;
          if (field.placeholder !== hint.textContent) field.placeholder = hint.textContent;
        } else {
          const saved = original.get(field);
          if (saved) {
            field.disabled = saved.disabled;
            field.placeholder = form.classList.contains("is_disabled") ? "对方正在输入，可继续输入..." : saved.placeholder;
            original.delete(field);
          }
        }
      }
      const field = form.querySelector<HTMLInputElement | HTMLTextAreaElement>("input,textarea");
      for (const button of Array.from(form.querySelectorAll<HTMLButtonElement>("button.ai_radio_dialog_send"))) {
        const disabled = locked || !field?.value.trim() || form.classList.contains("is_disabled") || form.classList.contains("is_over_limit");
        if (button.disabled !== disabled) button.disabled = disabled;
      }
    }
  }
  root.addEventListener("input", () => { queueMicrotask(refresh); });
  root.addEventListener("submit", (event) => {
    if (!enabled() && event.target instanceof HTMLFormElement && event.target.matches("form.ai_radio_dialog_input")) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  return refresh;
}

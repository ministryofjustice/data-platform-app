const HelpChat = {
  init() {
    const launcher = document.querySelector('[aria-controls="help-chat"]');
    const dialog = document.getElementById("help-chat");
    const form = document.getElementById("help-chat-form");
    const input = document.getElementById("help-chat-question");
    const messages = document.getElementById("help-chat-messages");
    const transcript = dialog?.querySelector(".app-help-chat__body");

    if (
      !launcher ||
      typeof dialog?.show !== "function" ||
      !form ||
      !input ||
      !messages ||
      !transcript
    )
      return;

    launcher.addEventListener("click", () => {
      if (dialog.open) {
        dialog.close();
      } else {
        dialog.show();
        launcher.setAttribute("aria-expanded", "true");
      }
    });
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.preventDefault();
        dialog.close();
      }
    });
    dialog.addEventListener("close", () => {
      if (dialog.open) return;

      launcher.setAttribute("aria-expanded", "false");
      if (dialog.contains(document.activeElement)) launcher.focus();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const question = input.value.trim();
      if (!question) return;

      const body = new URLSearchParams(new FormData(form));
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      input.focus({ preventScroll: true });
      dialog.querySelector(".app-help-chat__suggestions")?.remove();
      appendMessage(messages, question);
      input.value = "";
      const pending = appendMessage(messages, "Thinking...");
      transcript.scrollTop = transcript.scrollHeight;

      try {
        const response = await fetch(form.action, {
          method: "POST",
          body,
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        const result = await response.json();
        pending.textContent = response.ok
          ? result.answer
          : result.error ||
            "The assistant is temporarily unavailable. Please try again later.";

        if (response.ok && result.sources?.length) {
          const sources = document.createElement("ul");
          sources.className = "app-help-chat__sources";
          for (const source of result.sources) {
            const item = document.createElement("li");
            const link = document.createElement("a");
            link.href = source.url;
            link.textContent = source.title;
            item.append(link);
            sources.append(item);
          }
          pending.append(sources);
        }
      } catch {
        pending.textContent =
          "The assistant is temporarily unavailable. Please try again later.";
      } finally {
        submit.disabled = false;
      }
    });
    dialog
      .querySelectorAll(".app-help-chat__suggestions button")
      .forEach((button) => {
        button.addEventListener("click", () => {
          input.value = button.textContent.trim();
          form.requestSubmit();
        });
      });
    launcher.hidden = false;
  },
};

function appendMessage(container, text) {
  const message = document.createElement("div");
  message.className = "app-help-chat__message";
  message.textContent = text;
  container.append(message);
  return message;
}

export default HelpChat;

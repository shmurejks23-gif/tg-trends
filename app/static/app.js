/* Кнопка «Обновить сейчас», опрос состояния обновления, переключение темы, подтверждение удаления. */
(function () {
  const sync = document.getElementById("sync");
  const $ = (id) => document.getElementById(id);
  const loadedFinished = sync ? sync.dataset.finished : "";
  let timer;

  function render(s) {
    $("sync-when").textContent = s.finished_text ? "Обновлено " + s.finished_text : "Данные ещё не обновлялись";
    $("sync-next").textContent = s.running ? "" :
      s.next_text ? "Следующее обновление " + s.next_text :
      s.interval_min ? "" : "Автообновление выключено";

    const run = $("sync-run");
    run.disabled = s.running;
    run.textContent = s.running ? "Идёт обновление" : "Обновить сейчас";

    const progress = $("sync-progress");
    progress.hidden = !s.running;
    progress.classList.toggle("is-indeterminate", s.running && !s.total);
    $("sync-bar").style.width = s.total ? Math.round((s.done / s.total) * 100) + "%" : "";
    $("sync-stage").textContent = s.running ? s.stage : "";

    $("sync-msg").textContent = s.error ? "Ошибка: " + s.error : s.warning || "";
    $("sync-reload").hidden = s.running || !s.finished_at || s.finished_at === loadedFinished;
  }

  async function poll() {
    clearTimeout(timer);
    let running = false;
    try {
      const response = await fetch("/api/status", { cache: "no-store" });
      const s = await response.json();
      render(s);
      running = s.running;
    } catch (e) {
      running = false;
    }
    timer = setTimeout(poll, running ? 1500 : 20000);
  }

  if (sync) {
    $("sync-run").addEventListener("click", async () => {
      $("sync-run").disabled = true;
      try {
        const response = await fetch("/api/update", { method: "POST" });
        render(await response.json());
      } catch (e) {
        $("sync-msg").textContent = "Сервер не отвечает. Проверьте, что приложение запущено.";
      }
      setTimeout(poll, 400);
    });
    $("sync-reload").addEventListener("click", () => location.reload());
    poll();
  }

  const toggle = $("theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => {
      const root = document.documentElement;
      const next = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      try { localStorage.setItem("theme", next); } catch (e) {}
    });
  }

  document.querySelectorAll("select[data-navigate]").forEach((select) => {
    select.addEventListener("change", () => { window.location = select.value; });
  });

  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });
})();

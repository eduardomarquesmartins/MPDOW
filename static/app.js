(() => {
  const state = {
    jobs: new Map(),
    filter: "all",
    search: "",
    eventSource: null,
    reconnectTimer: null,
  };

  const els = {
    openDownloadsBtn: document.getElementById("open-downloads-btn"),
    badgeMode: document.getElementById("badge-mode"),
    ffmpegAlert: document.getElementById("ffmpeg-alert"),
    form: document.getElementById("download-form"),
    urlsInput: document.getElementById("urls-input"),
    bitrateSelect: document.getElementById("bitrate-select"),
    playlistCheckbox: document.getElementById("playlist-checkbox"),
    inspectBtn: document.getElementById("inspect-btn"),
    submitBtn: document.getElementById("submit-btn"),
    formFeedback: document.getElementById("form-feedback"),
    previewCard: document.getElementById("preview-card"),
    previewThumb: document.getElementById("preview-thumb"),
    previewSite: document.getElementById("preview-site"),
    previewPlaylistTag: document.getElementById("preview-playlist-tag"),
    previewTitle: document.getElementById("preview-title"),
    previewSub: document.getElementById("preview-sub"),
    previewPlaylistBox: document.getElementById("preview-playlist-box"),
    playlistNotice: document.getElementById("playlist-notice"),
    playlistList: document.getElementById("playlist-list"),
    closePreviewBtn: document.getElementById("close-preview-btn"),
    queueSummary: document.getElementById("queue-summary"),
    filterTabs: document.querySelectorAll(".tab[data-filter]"),
    searchInput: document.getElementById("search-input"),
    emptyState: document.getElementById("empty-state"),
    jobsList: document.getElementById("jobs-list"),
  };

  const STATUS_LABELS = {
    queued: "Na fila",
    downloading: "Baixando",
    converting: "Convertendo MP3",
    completed: "Concluído",
    failed: "Falhou",
    cancelled: "Cancelado",
  };

  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) {
      return "";
    }
    const total = Math.max(0, Math.floor(Number(seconds)));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) {
      return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    }
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const units = ["B", "KB", "MB", "GB"];
    let val = bytes;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx += 1;
    }
    return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  }

  function showFeedback(message, type = "error") {
    els.formFeedback.textContent = message;
    els.formFeedback.className = `form-feedback ${type}`;
  }

  function clearFeedback() {
    els.formFeedback.textContent = "";
    els.formFeedback.className = "form-feedback hidden";
  }

  function parseUrls() {
    return els.urlsInput.value
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function matchesFilter(job) {
    if (state.filter === "active") {
      if (!["queued", "downloading", "converting"].includes(job.status)) return false;
    } else if (state.filter === "completed") {
      if (job.status !== "completed") return false;
    } else if (state.filter === "failed") {
      if (!["failed", "cancelled"].includes(job.status)) return false;
    }

    if (state.search) {
      const q = state.search.toLowerCase();
      const haystack = [job.title, job.uploader, job.site, job.url]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(q)) return false;
    }

    return true;
  }

  function updateSummaryAndEmptyState() {
    const allJobs = Array.from(state.jobs.values());
    const completedCount = allJobs.filter((j) => j.status === "completed").length;
    const activeCount = allJobs.filter((j) =>
      ["queued", "downloading", "converting"].includes(j.status)
    ).length;

    els.queueSummary.textContent = `${allJobs.length} ${allJobs.length === 1 ? "item" : "itens"} · ${activeCount} em andamento · ${completedCount} concluído(s)`;

    let visibleCount = 0;
    for (const job of allJobs) {
      const card = document.getElementById(`job-${job.id}`);
      const visible = matchesFilter(job);
      if (card) {
        card.classList.toggle("hidden", !visible);
      }
      if (visible) visibleCount += 1;
    }

    els.emptyState.classList.toggle("hidden", visibleCount > 0);
  }

  function buildJobCard(job) {
    const card = document.createElement("article");
    card.className = "job-card";
    card.id = `job-${job.id}`;

    card.innerHTML = `
      <div class="job-thumb-wrap">
        <img class="job-thumb hidden" alt="" loading="lazy" />
        <span class="job-thumb-fallback" aria-hidden="true">♪</span>
      </div>
      <div class="job-body">
        <div class="job-top">
          <div>
            <h3 class="job-title"></h3>
            <p class="job-sub"></p>
          </div>
          <span class="status-pill"></span>
        </div>

        <div class="progress-wrap">
          <div class="progress-track">
            <div class="progress-fill"></div>
          </div>
          <div class="progress-meta">
            <span class="progress-pct">0%</span>
            <span class="progress-stats"></span>
          </div>
        </div>

        <p class="job-error hidden"></p>

        <div class="job-actions">
          <audio class="job-audio hidden" controls preload="none"></audio>
          <a class="btn btn-success btn-sm job-download-btn hidden" download>Baixar MP3</a>
          <button type="button" class="btn btn-secondary btn-sm job-retry-btn hidden">Tentar novamente</button>
          <button type="button" class="btn btn-danger btn-sm job-delete-btn">Remover</button>
        </div>
      </div>
    `;

    card.querySelector(".job-retry-btn").addEventListener("click", () => retryJob(job.id));
    card.querySelector(".job-delete-btn").addEventListener("click", () => deleteJob(job.id));

    return card;
  }

  function updateCardContent(card, job) {
    const thumbImg = card.querySelector(".job-thumb");
    const thumbFallback = card.querySelector(".job-thumb-fallback");
    if (job.thumbnail) {
      if (thumbImg.getAttribute("src") !== job.thumbnail) {
        thumbImg.src = job.thumbnail;
      }
      thumbImg.classList.remove("hidden");
      thumbFallback.classList.add("hidden");
    } else {
      thumbImg.classList.add("hidden");
      thumbFallback.classList.remove("hidden");
    }

    const titleEl = card.querySelector(".job-title");
    titleEl.textContent = job.title || job.url;

    const metaParts = [
      job.site || null,
      job.uploader || null,
      formatDuration(job.duration) || null,
      `${job.bitrate} kbps`,
      job.file_size ? formatBytes(job.file_size) : null,
    ].filter(Boolean);
    card.querySelector(".job-sub").textContent = metaParts.join(" · ");

    const pill = card.querySelector(".status-pill");
    pill.textContent = STATUS_LABELS[job.status] || job.status;
    pill.className = `status-pill status-${job.status}`;

    const isActive = ["queued", "downloading", "converting"].includes(job.status);
    const progressWrap = card.querySelector(".progress-wrap");
    progressWrap.classList.toggle("hidden", !isActive);

    if (isActive) {
      const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
      const fill = card.querySelector(".progress-fill");
      fill.style.width = `${pct}%`;
      fill.classList.toggle("converting", job.status === "converting");
      card.querySelector(".progress-pct").textContent =
        job.status === "converting" ? "Convertendo com FFmpeg..." : `${pct.toFixed(0)}%`;

      const stats = [job.speed, job.eta ? `ETA ${job.eta}` : null].filter(Boolean).join(" · ");
      card.querySelector(".progress-stats").textContent = stats;
    }

    const errorEl = card.querySelector(".job-error");
    if (job.error && ["failed", "cancelled"].includes(job.status)) {
      errorEl.textContent = job.error;
      errorEl.classList.remove("hidden");
    } else {
      errorEl.classList.add("hidden");
    }

    const audioEl = card.querySelector(".job-audio");
    const downloadBtn = card.querySelector(".job-download-btn");
    const retryBtn = card.querySelector(".job-retry-btn");
    const deleteBtn = card.querySelector(".job-delete-btn");

    if (job.status === "completed") {
      const inlineUrl = `/api/downloads/${encodeURIComponent(job.id)}/file?inline=1`;
      if (audioEl.getAttribute("src") !== inlineUrl) {
        audioEl.src = inlineUrl;
      }
      audioEl.classList.remove("hidden");

      downloadBtn.href = `/api/downloads/${encodeURIComponent(job.id)}/file`;
      downloadBtn.setAttribute("download", job.download_filename || `${job.id}.mp3`);
      downloadBtn.classList.remove("hidden");
    } else {
      if (!audioEl.classList.contains("hidden")) {
        audioEl.pause();
        audioEl.removeAttribute("src");
        audioEl.load();
      }
      audioEl.classList.add("hidden");
      downloadBtn.classList.add("hidden");
    }

    retryBtn.classList.toggle("hidden", !["failed", "cancelled"].includes(job.status));
    deleteBtn.textContent = isActive ? "Cancelar" : "Remover";
  }

  function upsertJob(job) {
    const isNew = !state.jobs.has(job.id);
    state.jobs.set(job.id, job);

    let card = document.getElementById(`job-${job.id}`);
    if (!card) {
      card = buildJobCard(job);
      if (isNew && els.jobsList.firstChild) {
        // Mantém os mais recentes no topo quando novos jobs são criados
        const firstId = els.jobsList.firstChild.id.replace("job-", "");
        const firstJob = state.jobs.get(firstId);
        if (!firstJob || (job.created_at || "") >= (firstJob.created_at || "")) {
          els.jobsList.prepend(card);
        } else {
          els.jobsList.appendChild(card);
        }
      } else {
        els.jobsList.appendChild(card);
      }
    }

    updateCardContent(card, job);
    updateSummaryAndEmptyState();
  }

  function removeJobFromDom(jobId) {
    state.jobs.delete(jobId);
    const card = document.getElementById(`job-${jobId}`);
    if (card) {
      const audio = card.querySelector("audio");
      if (audio) audio.pause();
      card.remove();
    }
    updateSummaryAndEmptyState();
  }

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      if (!res.ok) return;
      const data = await res.json();

      if (els.badgeMode) {
        const isLocal = data.local_mode !== false;
        els.badgeMode.textContent = isLocal ? "LOCAL" : "CLOUD";
        els.badgeMode.className = isLocal ? "env-pill" : "env-pill cloud";
      }

      if (els.openDownloadsBtn) {
        els.openDownloadsBtn.classList.toggle("hidden", data.local_mode === false);
      }

      if (data.ffmpeg_available) {
        els.ffmpegAlert.classList.add("hidden");
      } else {
        els.ffmpegAlert.classList.remove("hidden");
      }
    } catch {
      // Mantém a interface funcional caso o health check falhe temporariamente
    }
  }

  async function loadJobs() {
    try {
      const res = await fetch("/api/downloads");
      if (!res.ok) return;
      const jobs = await res.json();
      // Ordenado do mais recente para o mais antigo pela API
      for (const job of jobs) {
        upsertJob(job);
      }
      updateSummaryAndEmptyState();
    } catch (err) {
      console.error("Erro ao carregar histórico:", err);
    }
  }

  async function inspectFirstUrl() {
    clearFeedback();
    const urls = parseUrls();
    if (urls.length === 0) {
      showFeedback("Cole pelo menos uma URL para pré-visualizar.");
      return;
    }

    els.inspectBtn.disabled = true;
    els.inspectBtn.textContent = "Analisando...";

    try {
      const res = await fetch("/api/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: urls[0] }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Não foi possível analisar a página.");
      }

      els.previewSite.textContent = data.site || "Página";
      els.previewTitle.textContent = data.title || urls[0];

      const subParts = [
        data.uploader || null,
        formatDuration(data.duration) || null,
      ].filter(Boolean);
      els.previewSub.textContent = subParts.join(" · ") || urls[0];

      if (data.thumbnail) {
        els.previewThumb.src = data.thumbnail;
        els.previewThumb.classList.remove("hidden");
      } else {
        els.previewThumb.classList.add("hidden");
      }

      if (data.is_playlist) {
        els.previewPlaylistTag.classList.remove("hidden");
        els.previewPlaylistBox.classList.remove("hidden");
        els.playlistNotice.textContent =
          `Playlist detectada com ${data.entry_count} faixa(s) (limite por envio: ${data.max_playlist_items}). ` +
          `Marque "Baixar playlist inteira" se quiser enfileirar todas.`;
        els.playlistList.innerHTML = "";
        for (const entry of data.entries || []) {
          const li = document.createElement("li");
          const dur = formatDuration(entry.duration);
          li.textContent = dur ? `${entry.title} (${dur})` : entry.title;
          els.playlistList.appendChild(li);
        }
      } else {
        els.previewPlaylistTag.classList.add("hidden");
        els.previewPlaylistBox.classList.add("hidden");
      }

      els.previewCard.classList.remove("hidden");
    } catch (err) {
      showFeedback(err.message);
    } finally {
      els.inspectBtn.disabled = false;
      els.inspectBtn.textContent = "Pré-visualizar";
    }
  }

  async function submitDownloads(event) {
    event.preventDefault();
    clearFeedback();

    const urls = parseUrls();
    if (urls.length === 0) {
      showFeedback("Cole pelo menos uma URL válida.");
      return;
    }

    els.submitBtn.disabled = true;
    els.submitBtn.textContent = "Enfileirando...";

    try {
      const res = await fetch("/api/downloads", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          urls,
          bitrate: els.bitrateSelect.value,
          allow_playlist: els.playlistCheckbox.checked,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Falha ao enfileirar downloads.");
      }

      for (const job of data) {
        upsertJob(job);
      }

      els.urlsInput.value = "";
      els.previewCard.classList.add("hidden");
      showFeedback(`${data.length} download(s) adicionado(s) à fila.`, "success");
    } catch (err) {
      showFeedback(err.message);
    } finally {
      els.submitBtn.disabled = false;
      els.submitBtn.textContent = "Baixar MP3";
    }
  }

  async function retryJob(jobId) {
    try {
      const res = await fetch(`/api/downloads/${encodeURIComponent(jobId)}/retry`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Erro ao tentar novamente.");
      }
      upsertJob(data);
    } catch (err) {
      showFeedback(err.message);
    }
  }

  async function deleteJob(jobId) {
    try {
      const res = await fetch(`/api/downloads/${encodeURIComponent(jobId)}`, {
        method: "DELETE",
      });
      if (!res.ok && res.status !== 404) {
        const data = await res.json();
        throw new Error(data.detail || "Erro ao remover item.");
      }
      removeJobFromDom(jobId);
    } catch (err) {
      showFeedback(err.message);
    }
  }

  function connectEvents() {
    if (state.eventSource) {
      state.eventSource.close();
    }

    const source = new EventSource("/api/events");
    state.eventSource = source;

    source.addEventListener("job_updated", (event) => {
      try {
        const job = JSON.parse(event.data);
        upsertJob(job);
      } catch (err) {
        console.error("Evento SSE inválido:", err);
      }
    });

    source.addEventListener("job_deleted", (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload && payload.id) {
          removeJobFromDom(payload.id);
        }
      } catch (err) {
        console.error("Evento SSE inválido:", err);
      }
    });

    source.onerror = () => {
      source.close();
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(connectEvents, 3000);
    };
  }

  els.inspectBtn.addEventListener("click", inspectFirstUrl);
  els.form.addEventListener("submit", submitDownloads);
  els.closePreviewBtn.addEventListener("click", () => {
    els.previewCard.classList.add("hidden");
  });

  els.filterTabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      els.filterTabs.forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.filter = tab.dataset.filter || "all";
      updateSummaryAndEmptyState();
    });
  });

  els.searchInput.addEventListener("input", () => {
    state.search = els.searchInput.value.trim();
    updateSummaryAndEmptyState();
  });

  if (els.openDownloadsBtn) {
    els.openDownloadsBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/open-downloads", { method: "POST" });
        if (!res.ok) {
          const data = await res.json();
          throw new Error(data.detail || "Não foi possível abrir a pasta.");
        }
      } catch (err) {
        showFeedback(err.message);
      }
    });
  }

  loadHealth();
  loadJobs();
  connectEvents();
})();

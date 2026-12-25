const labels = {
  en: {
    settings: "Camera settings", camera: "Camera or archive", from: "From", to: "To",
    search: "Find recordings", recordings: "Recordings", archive: "Previous shared archive",
    empty: "No recordings in this time range.", noCameras: "No LegacyCam cameras are set up.",
    invalid: "Choose a valid time range.", error: "Could not load LegacyCam recordings.",
    loading: "Loading…", online: "Online", offline: "Offline", history: "Connectivity history",
    recordingOn: "Recording enabled", recordingOff: "Recording disabled",
    preview: "Rotation preview", motion: "Contains motion",
    previewError: "Preview unavailable. Check that the camera is online.",
    previewHelp: "Try a clockwise angle. Save it under Video in the camera settings.",
    people: "People", faces: "Faces", review: "Review detections",
    markPositive: "Mark a positive", useFrame: "Use current frame", saveCrop: "Save as positive",
    cropHelp: "Pause or seek to a frame. Draw a box around the subject, or use arrow keys to move it and Shift + arrows to resize.",
    cropSaved: "Positive example saved.", cropError: "Could not capture or save this frame.",
    confirmed: "Correct detection", rejected: "False positive", undo: "Remove feedback",
    showReviewed: "Show reviewed and similar", clearFeedback: "Reset camera feedback",
    resetPrompt: "Remove the saved examples for this camera?",
    noReview: "No detections to review in the available recordings.",
    reviewError: "Could not load or save detection feedback.",
    reviewView: "View", reviewSummary: "Summary of doubts", reviewAll: "All pending crops",
    confidence: "Model confidence", calibration: "Calibrate camera",
    calibrationHelp: "Leave the frame empty for 20 seconds. Then show one person with their face visible for 20 seconds. Start each step when ready.",
    calibrationUnavailable: "Bring the camera online and enable person and face detection.",
    emptyScene: "1. Empty scene", personScene: "2. Person and face", saveCalibration: "Apply calibration",
    cancelCalibration: "Cancel", calibrationFailed: "Capture failed. Check the image and detector and retry this step.",
    calibrationEmptyReady: "Empty scene captured. Walk into frame and start step 2.",
    calibrationPersonReady: "Person and face captured. Apply to save for this camera.",
    calibrationSaved: "Calibration applied.",
    calibrationPair: "Pair", calibrationUsed: "saved", calibrationFree: "empty",
    calibrationPairCount: "Pairs saved", calibrationReplace: "Replace this saved calibration pair?",
    previous: "Previous", next: "Next", play: "Play", close: "Close player",
  },
  it: {
    settings: "Impostazioni telecamere", camera: "Telecamera o archivio", from: "Da", to: "A",
    search: "Cerca registrazioni", recordings: "Registrazioni", archive: "Archivio condiviso precedente",
    empty: "Nessuna registrazione nell’intervallo selezionato.", noCameras: "Nessuna telecamera LegacyCam configurata.",
    invalid: "Seleziona un intervallo valido.", error: "Impossibile caricare le registrazioni LegacyCam.",
    loading: "Caricamento…", online: "Online", offline: "Offline", history: "Storico connessione",
    recordingOn: "Registrazione attiva", recordingOff: "Registrazione disattivata",
    preview: "Anteprima rotazione", motion: "Contiene movimento",
    previewError: "Anteprima non disponibile. Verifica che la telecamera sia online.",
    previewHelp: "Prova un angolo in senso orario. Salvalo nella sezione Video della telecamera.",
    people: "Persone", faces: "Volti", review: "Rivedi i rilevamenti",
    markPositive: "Segna come positivo", useFrame: "Usa il fotogramma corrente", saveCrop: "Salva come positivo",
    cropHelp: "Scegli un fotogramma e disegna un riquadro attorno al soggetto. Puoi usare le frecce per spostarlo e Maiusc + frecce per ridimensionarlo.",
    cropSaved: "Esempio positivo salvato.", cropError: "Impossibile acquisire o salvare il fotogramma.",
    confirmed: "Rilevamento corretto", rejected: "Falso positivo", undo: "Rimuovi giudizio",
    showReviewed: "Mostra già valutati e simili", clearFeedback: "Azzera riscontri della telecamera",
    resetPrompt: "Rimuovere tutti gli esempi salvati per questa telecamera?",
    noReview: "Nessun rilevamento da rivedere nelle registrazioni disponibili.",
    reviewError: "Impossibile caricare o salvare i giudizi sui rilevamenti.",
    reviewView: "Vista", reviewSummary: "Riepilogo dei dubbi", reviewAll: "Tutti i ritagli da valutare",
    confidence: "Confidenza del modello", calibration: "Calibra telecamera",
    calibrationHelp: "Lascia l’inquadratura vuota per 20 secondi. Poi resta in campo per 20 secondi con il viso visibile e senza altre persone. Avvia ogni fase quando sei pronto.",
    calibrationUnavailable: "Porta la telecamera online e abilita il rilevamento di persone e volti.",
    emptyScene: "1. Scena vuota", personScene: "2. Persona e viso", saveCalibration: "Applica calibrazione",
    cancelCalibration: "Annulla", calibrationFailed: "Campioni insufficienti. Controlla inquadratura e rilevatore e riprova questa fase.",
    calibrationEmptyReady: "Scena vuota acquisita. Entra nell’inquadratura e avvia la seconda fase.",
    calibrationPersonReady: "Persona e viso acquisiti. Applica per salvare su questa telecamera.",
    calibrationSaved: "Calibrazione applicata.",
    calibrationPair: "Coppia", calibrationUsed: "salvata", calibrationFree: "libera",
    calibrationPairCount: "Coppie salvate", calibrationReplace: "Sostituire questa coppia di calibrazione?",
    previous: "Precedente", next: "Avanti", play: "Riproduci", close: "Chiudi video",
  },
};

function localInput(date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

class LegacyCamPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._cameras = [];
    this._request = 0;
    this._page = 0;
    this._reviewRequest = 0;
    this._calibrationRequest = 0;
  }

  connectedCallback() {
    if (this._hass) this._load();
  }

  disconnectedCallback() {
    this._request++;
    this._reviewRequest++;
    this._closeVideo();
    this._closePreview();
    this._stopCalibrationPolling();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this.$ && this.isConnected) this._load();
    this._updateCameras();
  }

  async _load() {
    if (!this.$) this._render();
    const id = ++this._request;
    this.$.message.textContent = this.t.loading;
    try {
      const { cameras, archives } = await this._hass.callApi("GET", "legacycam/cameras");
      if (id !== this._request) return;
      this._cameras = cameras;
      this.$.camera.replaceChildren();
      for (const camera of cameras) this.$.camera.add(new Option(camera.name, `${camera.id}/camera`));
      for (const archive of archives) {
        this.$.camera.add(new Option(`${this.t.archive} · ${archive.name}`, `${archive.id}/archive`));
      }
      this._cameraList();
      this.$.search.disabled = !cameras.length;
      if (this.securityOnly) {
        this.$.reviewCamera.replaceChildren(...cameras.map(camera => new Option(camera.name, camera.id)));
        await this._loadReview(0);
      } else {
        const link = new URLSearchParams(window.location.search);
        const camera = link.get("camera");
        const clip = link.get("clip");
        const source = camera + "/camera";
        const openClip = clip && cameras.some(item => item.id === camera);
        if (openClip) {
          this.$.camera.value = source;
          const timestamp = link.get("start");
          const date = new Date(Number(timestamp) * 1000);
          if (timestamp && Number.isFinite(date.getTime())) {
            this.$.from.value = localInput(date);
            this.$.to.value = localInput(date);
          }
        }
        await this._search(0);
        if (openClip && this.isConnected && this._request === id + 1 && this.$.camera.value === source) {
          await this._play(source, clip);
        }
      }
    } catch (error) {
      if (id === this._request) (this.securityOnly ? this.$.reviewStatus : this.$.message).textContent = this.t.error;
    }
  }

  _render() {
    this.t = this._hass.language.startsWith("it") ? labels.it : labels.en;
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; color: var(--primary-text-color); }
        header { display: flex; align-items: center; gap: 12px; height: 56px; padding: 0 16px;
          background: var(--app-header-background-color); color: var(--app-header-text-color); font-size: 20px; }
        main { max-width: 930px; margin: auto; padding: 20px 16px 48px; display: grid; gap: 16px; }
        ha-card { padding: 16px; }
        a { color: var(--primary-color); }
        h2 { font-size: 20px; margin: 0 0 16px; }
        form, .row, nav { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
        form { align-items: end; }
        label { display: grid; gap: 4px; font-size: 14px; }
        button, select, input { color: inherit; background: var(--card-background-color); font: inherit;
          border: 1px solid var(--divider-color); border-radius: 6px; padding: 8px; }
        button { cursor: pointer; } button:disabled { opacity: .5; cursor: default; }
        a.play-link { display: inline-block; padding: 8px; border: 1px solid var(--divider-color);
          border-radius: 6px; color: inherit; text-decoration: none; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color); }
        .row { padding: 8px 0; border-top: 1px solid var(--divider-color); }
        .row strong { margin-inline-end: auto; }
        small, time { color: var(--secondary-text-color); }
        .dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block;
          background: var(--error-color, #db4437); margin-inline-end: 6px; }
        .badges { display: inline-flex; gap: 8px; align-items: center; flex-wrap: wrap; }
        .badge { display: inline-flex; gap: 4px; align-items: center; }
        .badge ha-icon { --mdc-icon-size: 19px; }
        #reviewCards { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px; }
        .review-card { display: grid; align-content: start; gap: 8px; border: 1px solid var(--divider-color);
          border-radius: 8px; padding: 10px; min-width: 0; }
        .review-card img { width: 100%; height: 168px; object-fit: contain; background: var(--secondary-background-color); }
        #calibrationPanel { margin-top: 16px; }
        #calibrationPanel summary { cursor: pointer; }
        #calibrationImage { max-width: 100%; max-height: 36vh; display: block; margin: 12px 0; }
        .dot.online { background: var(--success-color, #43a047); }
        #previewImage { display: block; max-width: 100%; max-height: 55vh; margin-top: 12px; }
        video { width: 100%; max-height: 65vh; margin-top: 12px; }
        #cropCanvas { display: block; max-width: 100%; max-height: 55vh; width: auto; height: auto;
          margin: 8px 0; touch-action: none; cursor: crosshair; }
        #cropEditor { margin-top: 12px; }
        [hidden] { display: none; }
      </style>
      <header><ha-menu-button></ha-menu-button>${this.securityOnly ? "LegacyCam Security" : "LegacyCam"}</header>
      <main>
        <ha-card ${this.securityOnly ? "hidden" : ""}>
          <a href="/config/integrations/integration/legacycam">${this.t.settings}</a>
          <p id="cameraEmpty" hidden>${this.t.noCameras}</p>
          <div id="cameras"></div>
          <div id="preview" hidden>
            <p id="previewTitle"></p>
            <label>${this.t.preview}
              <select id="previewAngle">
                <option value="0">0°</option><option value="90">90°</option>
                <option value="180">180°</option><option value="270">270°</option>
              </select>
            </label>
            <p id="previewStatus" role="status"></p>
            <img id="previewImage" alt="${this.t.preview}" hidden>
          </div>
        </ha-card>
        <ha-card ${this.securityOnly ? "hidden" : ""}>
          <h2>${this.t.recordings}</h2>
          <form id="filters">
            <label>${this.t.camera}<select id="camera"></select></label>
            <label>${this.t.from}<input id="from" type="datetime-local" required></label>
            <label>${this.t.to}<input id="to" type="datetime-local" required></label>
            <button type="submit" class="primary" id="search">${this.t.search}</button>
          </form>
          <p id="message" role="status"></p>
          <div id="clips"></div>
          <nav id="pages" hidden>
            <button type="button" id="prev">${this.t.previous}</button>
            <button type="button" id="next">${this.t.next}</button>
          </nav>
        </ha-card>
        <ha-card ${this.securityOnly ? "" : "hidden"}>
          <h2>${this.t.review}</h2>
          <nav>
            <label>${this.t.camera}<select id="reviewCamera"></select></label>
            <label>${this.t.reviewView}<select id="reviewMode">
              <option value="summary">${this.t.reviewSummary}</option>
              <option value="all">${this.t.reviewAll}</option>
              <option value="reviewed">${this.t.showReviewed}</option>
            </select></label>
            <button type="button" id="resetReview" disabled>${this.t.clearFeedback}</button>
          </nav>
          <details id="calibrationPanel">
            <summary>${this.t.calibration}</summary>
            <p>${this.t.calibrationHelp}</p>
            <p id="calibrationPairCount"></p>
            <img id="calibrationImage" alt="${this.t.preview}" hidden>
            <nav>
              <button type="button" id="calibrationEmpty" disabled>${this.t.emptyScene}</button>
              <button type="button" id="calibrationPerson" disabled>${this.t.personScene}</button>
              <label>${this.t.calibrationPair}<select id="calibrationSlot" disabled></select></label>
              <button type="button" id="calibrationSave" disabled>${this.t.saveCalibration}</button>
              <button type="button" id="calibrationCancel" disabled>${this.t.cancelCalibration}</button>
            </nav>
            <p id="calibrationStatus" role="status"></p>
          </details>
          <p id="reviewStatus" role="status"></p>
          <div id="reviewCards"></div>
          <nav id="reviewPages" hidden>
            <button type="button" id="reviewPrev">${this.t.previous}</button>
            <button type="button" id="reviewNext">${this.t.next}</button>
          </nav>
        </ha-card>
        <ha-card id="player" hidden>
          <nav>
            <button type="button" id="close">${this.t.close}</button>
            <button type="button" id="markPositive" hidden disabled>${this.t.markPositive}</button>
          </nav>
          <video id="video" controls playsinline preload="auto"></video>
          <div id="cropEditor" hidden>
            <p id="cropHelp">${this.t.cropHelp}</p>
            <button type="button" id="useFrame">${this.t.useFrame}</button>
            <canvas id="cropCanvas" tabindex="0" aria-describedby="cropHelp"></canvas>
            <nav>
              <label>
                <select id="cropKind" aria-label="${this.t.markPositive}">
                  <option value="people">${this.t.people}</option>
                  <option value="faces">${this.t.faces}</option>
                </select>
              </label>
              <button type="button" id="saveCrop" class="primary" disabled>${this.t.saveCrop}</button>
            </nav>
            <p id="cropStatus" role="status"></p>
          </div>
        </ha-card>
      </main>`;
    this.$ = Object.fromEntries([...this.shadowRoot.querySelectorAll("[id]")].map((el) => [el.id, el]));
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    menu.hass = this._hass;
    menu.narrow = Boolean(this.narrow);
    this.$.from.value = localInput(new Date(Date.now() - 24 * 3600000));
    this.$.to.value = localInput(new Date());
    this.$.filters.addEventListener("submit", (event) => {
      event.preventDefault();
      this._search(0);
    });
    this.$.camera.addEventListener("change", () => this._search(0));
    this.$.prev.addEventListener("click", () => this._search(this._page - 1));
    this.$.next.addEventListener("click", () => this._search(this._page + 1));
    this.$.previewAngle.addEventListener("change", () => this._preview(this._previewCamera));
    this.$.reviewCamera.addEventListener("change", () => {
      this._request++;
      this._closeVideo();
      this._loadReview(0);
      this._refreshCalibration();
    });
    this.$.reviewMode.addEventListener("change", () => this._loadReview(0));
    this.$.calibrationPanel.addEventListener("toggle", () => this._refreshCalibration());
    this.$.calibrationEmpty.addEventListener("click", () => this._refreshCalibration("empty"));
    this.$.calibrationPerson.addEventListener("click", () => this._refreshCalibration("person"));
    this.$.calibrationSave.addEventListener("click", () => this._refreshCalibration("save"));
    this.$.calibrationCancel.addEventListener("click", () => this._refreshCalibration("cancel"));
    this.$.reviewPrev.addEventListener("click", () => this._loadReview(this._reviewPage - 1));
    this.$.reviewNext.addEventListener("click", () => this._loadReview(this._reviewPage + 1));
    this.$.resetReview.addEventListener("click", () => {
      if (window.confirm(this.t.resetPrompt)) this._saveReview({ reset: true });
    });
    this.$.markPositive.addEventListener("click", () => this._captureCrop());
    this.$.useFrame.addEventListener("click", () => this._captureCrop());
    this.$.saveCrop.addEventListener("click", () => this._saveCrop());
    this.$.video.addEventListener("loadeddata", () => {
      if (!this._playing?.cropAvailable) return;
      this.$.markPositive.disabled = false;
      if (this._playing.openCrop) this._captureCrop();
    });
    this.$.cropCanvas.addEventListener("pointerdown", (event) => {
      if (!this._cropFrame || !event.isPrimary || event.button !== 0) return;
      this._cropAnchor = this._cropPoint(event);
      event.currentTarget.focus();
      event.currentTarget.setPointerCapture(event.pointerId);
      this._resizeCrop(event);
    });
    this.$.cropCanvas.addEventListener("pointermove", (event) => this._resizeCrop(event));
    this.$.cropCanvas.addEventListener("pointerup", (event) => {
      this._resizeCrop(event);
      this._cropAnchor = undefined;
    });
    this.$.cropCanvas.addEventListener("lostpointercapture", () => { this._cropAnchor = undefined; });
    this.$.cropCanvas.addEventListener("keydown", (event) => this._cropKey(event));
    this.$.close.addEventListener("click", () => this._closeVideo());
  }

  _cameraList() {
    this.$.cameraEmpty.hidden = Boolean(this._cameras.length);
    this.$.cameras.replaceChildren();
    for (const camera of this._cameras) {
      const row = document.createElement("div");
      row.className = "row";
      const title = document.createElement("strong");
      title.textContent = `${camera.name} · ${camera.address}`;
      const state = document.createElement("span");
      state.dataset.state = camera.id;
      const recording = document.createElement("small");
      recording.dataset.recording = camera.id;
      row.append(title, state, recording);
      const preview = document.createElement("button");
      preview.textContent = this.t.preview;
      preview.addEventListener("click", () => {
        if (this._previewCamera === camera) {
          this._closePreview();
          return;
        }
        this.$.previewAngle.value = String(camera.rotation);
        this._preview(camera);
      });
      row.append(preview);
      if (camera.connectivity) {
        const history = document.createElement("button");
        history.textContent = this.t.history;
        history.addEventListener("click", () => this.dispatchEvent(new CustomEvent("hass-more-info", {
          detail: { entityId: camera.connectivity }, bubbles: true, composed: true,
        })));
        row.append(history);
      }
      this.$.cameras.append(row);
    }
    this._updateCameras();
  }

  _closePreview() {
    this._previewCamera = undefined;
    this._previewRequest = undefined;
    if (this._previewUrl) URL.revokeObjectURL(this._previewUrl);
    this._previewUrl = undefined;
    if (this.$) {
      this.$.preview.hidden = true;
      this.$.previewImage.removeAttribute("src");
    }
  }

  async _preview(camera) {
    this._closePreview();
    this._previewCamera = camera;
    this.$.preview.hidden = false;
    this.$.previewTitle.textContent = camera.name;
    this.$.previewImage.hidden = true;
    this.$.previewStatus.textContent = this.t.loading;
    const request = Symbol();
    this._previewRequest = request;
    try {
      const url = "/api/legacycam/preview/" + encodeURIComponent(camera.id);
      const response = await this._hass.fetchWithAuth(url + "?rotation=" + this.$.previewAngle.value);
      if (!response.ok) throw new Error(response.statusText);
      const image = await response.blob();
      if (request !== this._previewRequest) return;
      this._previewUrl = URL.createObjectURL(image);
      this.$.previewImage.src = this._previewUrl;
      this.$.previewImage.hidden = false;
      this.$.previewStatus.textContent = this.t.previewHelp;
    } catch (error) {
      if (request === this._previewRequest) this.$.previewStatus.textContent = this.t.previewError;
    }
  }

  _updateCameras() {
    if (!this.$) return;
    for (const camera of this._cameras) {
      const state = this.$.cameras.querySelector(`[data-state="${CSS.escape(camera.id)}"]`);
      const recording = this.$.cameras.querySelector(`[data-recording="${CSS.escape(camera.id)}"]`);
      const online = this._hass.states[camera.connectivity]?.state === "on";
      const text = online ? this.t.online : this.t.offline;
      if (state && state.textContent !== text) {
        const dot = document.createElement("span");
        dot.className = online ? "dot online" : "dot";
        dot.setAttribute("aria-hidden", "true");
        state.replaceChildren(dot, text);
      }
      if (recording) {
        const active = this._hass.states[camera.recording]?.state === "on";
        recording.textContent = active ? this.t.recordingOn : this.t.recordingOff;
      }
    }
  }

  async _search(page) {
    const id = ++this._request;
    this._closeVideo();
    this.$.clips.replaceChildren();
    this.$.pages.hidden = true;
    const source = this.$.camera.value;
    if (!source) {
      this.$.message.textContent = "";
      return;
    }

    const start = new Date(this.$.from.value).getTime() / 1000;
    const end = new Date(this.$.to.value).getTime() / 1000 + 59;
    if (!Number.isFinite(start) || !Number.isFinite(end) || start > end) {
      this.$.message.textContent = this.t.invalid;
      return;
    }

    this.$.message.textContent = this.t.loading;
    try {
      const query = new URLSearchParams({ start, end, page });
      const { clips, has_next: next } = await this._hass.callApi("GET", `legacycam/recordings/${source}?${query}`);
      if (id !== this._request) return;
      this._page = page;
      this.$.message.textContent = clips.length ? "" : this.t.empty;
      this.$.prev.disabled = page === 0;
      this.$.next.disabled = !next;
      this.$.pages.hidden = !page && !next;
      const format = new Intl.DateTimeFormat(this._hass.language, { dateStyle: "medium", timeStyle: "medium" });
      for (const clip of clips) {
        const row = document.createElement("div");
        row.className = "row";
        const title = document.createElement("strong");
        title.textContent = format.formatRange(new Date(clip.start * 1000), new Date(clip.end * 1000));
        const badges = document.createElement("span");
        badges.className = "badges";
        if (clip.motion) {
          const dot = document.createElement("span");
          dot.className = "dot";
          dot.title = this.t.motion;
          dot.setAttribute("role", "img");
          dot.setAttribute("aria-label", this.t.motion);
          badges.append(dot);
        }
        for (const [kind, icon] of [["people", "mdi:account"], ["faces", "mdi:face-recognition"]]) {
          if (clip[kind] > 0) badges.append(this._badge(kind, icon, clip[kind]));
        }
        const play = document.createElement("button");
        play.textContent = this.t.play;
        play.addEventListener("click", () => this._play(source, clip.name));
        row.append(title, badges, play);
        if (source.endsWith("/camera")) {
          const positive = document.createElement("button");
          positive.type = "button";
          positive.textContent = this.t.markPositive;
          positive.addEventListener("click", () => this._play(source, clip.name, true));
          row.append(positive);
        }
        this.$.clips.append(row);
      }
    } catch (error) {
      if (id === this._request) this.$.message.textContent = this.t.error;
    }
  }

  _badge(kind, icon, count) {
    const badge = document.createElement("span");
    badge.className = "badge";
    if (count !== undefined) badge.setAttribute("aria-label", this.t[kind] + " " + count);
    const symbol = document.createElement("ha-icon");
    symbol.icon = icon;
    symbol.setAttribute("aria-hidden", "true");
    badge.append(symbol, count === undefined ? this.t[kind] : String(count));
    return badge;
  }

  async _loadReview(page) {
    const id = ++this._reviewRequest;
    const camera = this.$.reviewCamera.value;
    this.$.reviewCards.replaceChildren();
    this.$.reviewPages.hidden = true;
    this.$.resetReview.disabled = true;
    if (!camera) {
      this.$.reviewStatus.textContent = this.t.noCameras;
      return;
    }
    this.$.reviewStatus.textContent = this.t.loading;
    try {
      const mode = this.$.reviewMode.value;
      const query = new URLSearchParams({ page, mode, reviewed: mode === "reviewed" ? 1 : 0 });
      const result = await this._hass.callApi("GET", "legacycam/security/" + encodeURIComponent(camera) + "?" + query);
      if (id !== this._reviewRequest) return;
      this._reviewPage = page;
      this.$.resetReview.disabled = !result.examples;
      this.$.reviewPages.hidden = page === 0 && !result.has_next;
      this.$.reviewPrev.disabled = page === 0;
      this.$.reviewNext.disabled = !result.has_next;
      this.$.reviewStatus.textContent = result.cards.length ? "" : this.t.noReview;
      for (const item of result.cards) this.$.reviewCards.append(this._reviewCard(camera, item));
    } catch (error) {
      if (id === this._reviewRequest) this.$.reviewStatus.textContent = this.t.reviewError;
    }
  }

  _reviewCard(camera, item) {
    const card = document.createElement("article");
    card.className = "review-card";
    const image = document.createElement("img");
    image.src = "data:image/jpeg;base64," + item.image;
    image.alt = this.t[item.kind];
    image.loading = "lazy";
    const recorded = document.createElement("time");
    const date = new Date(item.start * 1000);
    recorded.dateTime = date.toISOString();
    recorded.textContent = new Intl.DateTimeFormat(
      this._hass.language, { dateStyle: "medium", timeStyle: "short" },
    ).format(date);
    card.append(this._badge(item.kind, item.kind === "faces" ? "mdi:face-recognition" : "mdi:account"), recorded, image);
    if (typeof item.score === "number") {
      const confidence = document.createElement("small");
      confidence.textContent = this.t.confidence + " " + Math.round(item.score * 100) + "%";
      card.append(confidence);
    }
    if (item.label || item.similar) {
      const status = document.createElement("small");
      const label = (item.label || item.similar) === "true" ? this.t.confirmed : this.t.rejected;
      status.textContent = item.similar ? (this._hass.language.startsWith("it") ? "Simile · " : "Similar · ") + label : label;
      card.append(status);
    }
    const actions = document.createElement("nav");
    for (const [label, caption] of [["true", this.t.confirmed], ["false", this.t.rejected], [null, this.t.undo]]) {
      if (label === null && !item.label) continue;
      const button = document.createElement("button");
      button.textContent = caption;
      button.addEventListener("click", () => this._saveReview({clip: item.clip, index: item.index, label}, actions));
      actions.append(button);
    }
    const play = document.createElement("a");
    play.className = "play-link";
    play.textContent = this.t.play;
    const link = new URLSearchParams({ camera, clip: item.clip, start: item.start });
    play.href = "/legacycam?" + link;
    actions.append(play);
    card.append(actions);
    return card;
  }

  _stopCalibrationPolling() {
    this._calibrationRequest++;
    clearTimeout(this._calibrationTimer);
    const image = this.$?.calibrationImage;
    image?.removeAttribute("src");
    if (image) image.hidden = true;
  }

  async _refreshCalibration(action) {
    if (!this.$?.calibrationPanel.open) {
      this._stopCalibrationPolling();
      return;
    }
    const payload = {action};
    const slot = this.$.calibrationSlot;
    if (action === "save") {
      payload.slot = Number(slot.value);
      payload.replace = this._calibrationSlots?.includes(payload.slot) === true;
      if (payload.replace && !window.confirm(this.t.calibrationReplace)) return;
    }
    const id = ++this._calibrationRequest;
    clearTimeout(this._calibrationTimer);
    const controls = [this.$.calibrationEmpty, this.$.calibrationPerson, this.$.calibrationSave, this.$.calibrationCancel, slot];
    if (action) controls.forEach(button => { button.disabled = true; });
    const camera = this._cameras.find(item => item.id === this.$.reviewCamera.value);
    const image = this.$.calibrationImage;
    if (!camera) return;
    const entity = camera.camera_entity;
    const token = this._hass.states[entity]?.attributes?.access_token;
    const src = token ? this._hass.hassUrl(`/api/camera_proxy_stream/${entity}?token=${encodeURIComponent(token)}`) : "";
    if (src && image.src !== src) image.src = src;
    if (!src) image.removeAttribute("src");
    image.hidden = !src;
    const endpoint = "legacycam/security/" + encodeURIComponent(camera.id) + "/calibration";
    let message = "";
    try {
      if (action) await this._hass.callApi("POST", endpoint, payload);
      if (action === "save") message = this.t.calibrationSaved;
    } catch (error) {
      message = this.t.calibrationFailed;
    }
    try {
      const state = await this._hass.callApi("GET", endpoint);
      if (id !== this._calibrationRequest) return;
      const selected = this._calibrationCamera === camera.id && message !== this.t.calibrationSaved
        ? slot.value : "";
      this._calibrationCamera = camera.id;
      this._calibrationSlots = state.saved_slots;
      const options = Array.from({length: state.max_slots}, (_, index) => {
        const number = index + 1;
        const status = state.saved_slots.includes(number) ? this.t.calibrationUsed : this.t.calibrationFree;
        return new Option(`${number} · ${status}`, String(number));
      });
      slot.replaceChildren(...options);
      const free = options.find(option => !state.saved_slots.includes(Number(option.value)));
      slot.value = selected || free?.value || "1";
      this.$.calibrationPairCount.textContent = `${this.t.calibrationPairCount} ${state.saved_slots.length}/${state.max_slots}`;
      this.$.calibrationEmpty.disabled = !state.available || state.remaining > 0;
      this.$.calibrationPerson.disabled = !state.available || state.remaining > 0 ||
        !(state.phase === "person" || state.phase === "empty" && state.ready);
      this.$.calibrationSave.disabled = !state.available || state.phase !== "person" || !state.ready;
      slot.disabled = this.$.calibrationSave.disabled;
      this.$.calibrationCancel.disabled = !state.phase;
      if (state.remaining) {
        message = `${state.phase === "empty" ? this.t.emptyScene : this.t.personScene} · ${state.remaining} s`;
      } else if (!message && state.phase) {
        message = state.ready
          ? state.phase === "empty" ? this.t.calibrationEmptyReady : this.t.calibrationPersonReady
          : this.t.calibrationFailed;
      }
      this.$.calibrationStatus.textContent = state.available ? message : this.t.calibrationUnavailable;
      if (action === "save" && message === this.t.calibrationSaved) this._loadReview(0);
      if (state.remaining) this._calibrationTimer = setTimeout(() => this._refreshCalibration(), 1000);
    } catch (error) {
      if (id === this._calibrationRequest) {
        controls.forEach(button => { button.disabled = true; });
        this.$.calibrationStatus.textContent = this.t.calibrationFailed;
      }
    }
  }

  async _saveReview(payload, actions) {
    const camera = this.$.reviewCamera.value;
    const buttons = actions ? [...actions.querySelectorAll("button")] : [this.$.resetReview];
    buttons.forEach(button => { button.disabled = true; });
    try {
      await this._hass.callApi("POST", "legacycam/security/" + encodeURIComponent(camera), payload);
      if (camera === this.$.reviewCamera.value) await this._loadReview(0);
    } catch (error) {
      if (camera === this.$.reviewCamera.value) this.$.reviewStatus.textContent = this.t.reviewError;
      buttons.forEach(button => { button.disabled = false; });
    }
  }

  async _play(source, name, openCrop = false) {
    const id = ++this._request;
    this._closeVideo();
    const message = this.securityOnly ? this.$.reviewStatus : this.$.message;
    try {
      const { url } = await this._hass.callApi(
        "GET", `legacycam/recordings/${source}?clip=${encodeURIComponent(name)}`
      );
      if (id !== this._request) return;
      const cropAvailable = !this.securityOnly && source.endsWith("/camera");
      this._playing = { camera: source.split("/")[0], name, cropAvailable, openCrop };
      message.textContent = "";
      this.$.player.hidden = false;
      this.$.markPositive.hidden = !cropAvailable;
      this.$.markPositive.disabled = true;
      this.$.video.src = url;
      this.$.player.scrollIntoView({ block: "nearest" });
      if (!openCrop) this.$.video.play().catch(() => {});
    } catch (error) {
      if (id === this._request) message.textContent = this.t.error;
    }
  }

  _captureCrop() {
    const video = this.$.video;
    if (!this._playing?.cropAvailable || video.readyState < 2 || video.seeking || !video.videoWidth) return;
    this._playing.openCrop = false;
    video.pause();
    const width = Math.min(640, video.videoWidth);
    const height = Math.max(1, Math.round(width * video.videoHeight / video.videoWidth));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    canvas.getContext("2d").drawImage(video, 0, 0, width, height);
    this._cropFrame = { canvas, time: video.currentTime };
    this._cropBox = [0.2, 0.2, 0.8, 0.8];
    this.$.cropCanvas.width = width;
    this.$.cropCanvas.height = height;
    this.$.cropStatus.textContent = "";
    this.$.cropEditor.hidden = false;
    this._drawCrop();
    this.$.cropCanvas.focus();
  }

  _cropPoint(event) {
    const rect = this.$.cropCanvas.getBoundingClientRect();
    const limit = value => Math.max(0, Math.min(1, value));
    return [limit((event.clientX - rect.left) / rect.width), limit((event.clientY - rect.top) / rect.height)];
  }

  _resizeCrop(event) {
    if (!this._cropAnchor || !event.isPrimary) return;
    const [x0, y0] = this._cropAnchor;
    const [x1, y1] = this._cropPoint(event);
    this._cropBox = [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)];
    this._drawCrop();
  }

  _cropKey(event) {
    const directions = { ArrowLeft: [-0.02, 0], ArrowRight: [0.02, 0], ArrowUp: [0, -0.02], ArrowDown: [0, 0.02] };
    if (!this._cropBox || !directions[event.key]) return;
    event.preventDefault();
    let [dx, dy] = directions[event.key];
    const [x0, y0, x1, y1] = this._cropBox;
    if (event.shiftKey) {
      this._cropBox = [x0, y0, Math.max(x0 + 0.03, Math.min(1, x1 + dx)), Math.max(y0 + 0.03, Math.min(1, y1 + dy))];
    } else {
      dx = Math.max(-x0, Math.min(1 - x1, dx));
      dy = Math.max(-y0, Math.min(1 - y1, dy));
      this._cropBox = [x0 + dx, y0 + dy, x1 + dx, y1 + dy];
    }
    this._drawCrop();
  }

  _drawCrop() {
    const canvas = this.$.cropCanvas;
    const context = canvas.getContext("2d");
    context.drawImage(this._cropFrame.canvas, 0, 0);
    const [x0, y0, x1, y1] = this._cropBox;
    context.strokeStyle = "#ffda57";
    context.lineWidth = 3;
    context.strokeRect(x0 * canvas.width, y0 * canvas.height, (x1 - x0) * canvas.width, (y1 - y0) * canvas.height);
    this.$.saveCrop.disabled = this._cropPending || x1 - x0 < 0.02 || y1 - y0 < 0.02;
  }

  async _saveCrop() {
    if (!this._cropFrame || !this._playing || this.$.saveCrop.disabled) return;
    const playing = this._playing;
    const frame = this._cropFrame;
    this._cropPending = true;
    this._drawCrop();
    try {
      await this._hass.callApi("POST", "legacycam/security/" + encodeURIComponent(playing.camera) + "/positive", {
        clip: playing.name, time: frame.time, kind: this.$.cropKind.value, box: this._cropBox,
      });
      if (this._cropFrame === frame) this.$.cropStatus.textContent = this.t.cropSaved;
    } catch (error) {
      if (this._cropFrame === frame) this.$.cropStatus.textContent = this.t.cropError;
    } finally {
      this._cropPending = false;
      if (this._cropFrame) this._drawCrop();
    }
  }

  _closeVideo() {
    if (!this.$) return;
    this._playing = undefined;
    this._cropFrame = undefined;
    this._cropAnchor = undefined;
    this.$.cropEditor.hidden = true;
    this.$.video.removeAttribute("src");
    this.$.video.load();
    this.$.player.hidden = true;
  }

}

customElements.define("legacycam-panel", LegacyCamPanel);


class LegacyCamSecurityPanel extends LegacyCamPanel {
  constructor() {
    super();
    this.securityOnly = true;
  }
}

customElements.define("legacycam-security-panel", LegacyCamSecurityPanel);

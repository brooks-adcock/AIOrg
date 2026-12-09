(() => {
  const DEFAULT_API = "http://localhost:8888";
  const DAILY_CDN = "https://unpkg.com/@daily-co/daily-js";

  function errorMessage(data, status) {
    if (!data) return `HTTP ${status}`;
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
    }
    return data.error || `HTTP ${status}`;
  }

  function loadDaily() {
    if (window.Daily) return Promise.resolve(window.Daily);
    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[src="${DAILY_CDN}"]`);
      if (existing) {
        existing.addEventListener("load", () => resolve(window.Daily));
        existing.addEventListener("error", () => reject(new Error("Failed to load Daily.js")));
        return;
      }
      const script = document.createElement("script");
      script.src = DAILY_CDN;
      script.async = true;
      script.onload = () => {
        if (!window.Daily) {
          reject(new Error("Daily.js loaded but window.Daily is missing"));
          return;
        }
        resolve(window.Daily);
      };
      script.onerror = () => reject(new Error("Failed to load Daily.js"));
      document.head.appendChild(script);
    });
  }

  class AiorgSdr extends HTMLElement {
    static get observedAttributes() {
      return ["embed-key", "api-base", "variant", "label"];
    }

    connectedCallback() {
      this._render();
    }

    disconnectedCallback() {
      this._teardownCall();
    }

    attributeChangedCallback() {
      if (this.isConnected) this._render();
    }

    _teardownCall() {
      const call = this._callFrame;
      this._callFrame = null;
      if (!call) return;
      try {
        call.leave().catch(() => undefined);
      } catch (_) {
        /* ignore */
      }
      try {
        call.destroy();
      } catch (_) {
        /* ignore */
      }
    }

    _render() {
      this._teardownCall();
      const label = this.getAttribute("label") || "Talk to our SDR";
      this.innerHTML = "";
      const root = document.createElement("div");
      root.style.cssText =
        "font-family: ui-sans-serif, system-ui, sans-serif; display: grid; gap: 12px; max-width: 720px;";

      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = label;
      btn.style.cssText =
        "appearance:none;border:0;border-radius:10px;padding:12px 18px;font-size:16px;font-weight:600;cursor:pointer;background:#111;color:#fff;";

      const status = document.createElement("div");
      status.style.cssText = "font-size:13px;color:#555;min-height:1.2em;";

      const stage = document.createElement("div");
      stage.style.cssText =
        "display:none;width:100%;aspect-ratio:16/10;border:1px solid #ddd;border-radius:12px;overflow:hidden;background:#000;";

      const done = document.createElement("button");
      done.type = "button";
      done.textContent = "I'm done — save transcript";
      done.style.cssText =
        "display:none;appearance:none;border:1px solid #ccc;border-radius:8px;padding:8px 12px;font-size:13px;cursor:pointer;background:#fff;";

      btn.addEventListener("click", () => this._start(btn, stage, status, done));
      root.append(btn, status, stage, done);
      this.append(root);
    }

    async _start(btn, stage, status, done) {
      const embedKey = this.getAttribute("embed-key");
      const apiBase = (this.getAttribute("api-base") || DEFAULT_API).replace(/\/$/, "");
      const variant = this.getAttribute("variant");
      if (!embedKey) {
        status.textContent = "Missing embed-key";
        return;
      }

      this._teardownCall();
      this._completing = false;
      btn.disabled = true;
      status.textContent = "Starting session…";

      try {
        const body = { embed_key: embedKey };
        if (variant) body.variant = variant;
        const res = await fetch(`${apiBase}/v1/embed/sessions`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(errorMessage(data, res.status));

        const url = data.conversation_url || data.room_url;
        if (!url) throw new Error("No conversation URL returned");

        const Daily = await loadDaily();
        stage.style.display = "block";
        stage.replaceChildren();

        const callFrame = Daily.createFrame({
          iframeStyle: {
            width: "100%",
            height: "100%",
            border: "0",
          },
          showLeaveButton: true,
        });
        this._callFrame = callFrame;
        stage.appendChild(callFrame.iframe());

        const onEnded = () => {
          if (this._completing) return;
          status.textContent = "Call ended — saving transcript…";
          done.style.display = "inline-block";
          this._complete(apiBase, data.session_id, status, btn, { auto: true });
        };
        callFrame.on("left-meeting", onEnded);
        callFrame.on("error", (ev) => {
          status.textContent = `Call error: ${(ev && ev.errorMsg) || "unknown"}`;
          btn.disabled = false;
        });

        await callFrame.join({ url });
        status.textContent = `Connected (variant ${data.variant}). Leave the call when finished — transcript saves automatically.`;
        done.style.display = "inline-block";
        done.onclick = () => this._complete(apiBase, data.session_id, status, btn, { auto: false });
      } catch (err) {
        status.textContent = err.message || String(err);
        btn.disabled = false;
        this._teardownCall();
      }
    }

    async _complete(apiBase, sessionId, status, btn, opts = {}) {
      if (this._completing) return;
      this._completing = true;
      const maxAttempts = opts.auto ? 8 : 1;
      const delayMs = 2500;

      try {
        for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
          const res = await fetch(`${apiBase}/v1/embed/sessions/${sessionId}/complete`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: "{}",
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(errorMessage(data, res.status));

          if (data.status === "pending_transcript") {
            status.textContent =
              attempt < maxAttempts
                ? `Transcript not ready yet — retrying (${attempt}/${maxAttempts})…`
                : "Transcript not ready yet — try again shortly.";
            if (attempt < maxAttempts) {
              await new Promise((r) => setTimeout(r, delayMs));
              continue;
            }
            return;
          }

          status.textContent = data.deduped
            ? "Transcript already saved."
            : `Transcript saved (${data.context_id}).`;
          this._teardownCall();
          return;
        }
      } catch (err) {
        status.textContent = `Call ended; transcript sync: ${err.message || err}`;
      } finally {
        this._completing = false;
        btn.disabled = false;
      }
    }
  }

  if (!customElements.get("aiorg-sdr")) {
    customElements.define("aiorg-sdr", AiorgSdr);
  }
})();

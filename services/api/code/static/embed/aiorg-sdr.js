(() => {
  const DEFAULT_API = "http://localhost:8888";

  function errorMessage(data, status) {
    if (!data) return `HTTP ${status}`;
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
    }
    return data.error || `HTTP ${status}`;
  }

  class AiorgSdr extends HTMLElement {
    static get observedAttributes() {
      return ["embed-key", "api-base", "variant", "label"];
    }

    connectedCallback() {
      this._render();
    }

    attributeChangedCallback() {
      if (this.isConnected) this._render();
    }

    _render() {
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
      btn.addEventListener("click", () => this._start(btn, frame, status, done));

      const status = document.createElement("div");
      status.style.cssText = "font-size:13px;color:#555;min-height:1.2em;";

      const frame = document.createElement("iframe");
      frame.allow = "camera; microphone; autoplay; display-capture; clipboard-write";
      frame.style.cssText =
        "display:none;width:100%;aspect-ratio:16/10;border:1px solid #ddd;border-radius:12px;background:#000;";

      const done = document.createElement("button");
      done.type = "button";
      done.textContent = "I'm done — save transcript";
      done.style.cssText =
        "display:none;appearance:none;border:1px solid #ccc;border-radius:8px;padding:8px 12px;font-size:13px;cursor:pointer;background:#fff;";

      root.append(btn, status, frame, done);
      this.append(root);
    }

    async _start(btn, frame, status, done) {
      const embedKey = this.getAttribute("embed-key");
      const apiBase = (this.getAttribute("api-base") || DEFAULT_API).replace(/\/$/, "");
      const variant = this.getAttribute("variant");
      if (!embedKey) {
        status.textContent = "Missing embed-key";
        return;
      }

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

        const url = data.room_url || data.conversation_url;
        if (!url) throw new Error("No conversation URL returned");

        frame.style.display = "block";
        frame.src = url;
        status.textContent = `Connected (variant ${data.variant}). End the call in the room when finished.`;

        done.style.display = "inline-block";
        done.onclick = () => this._complete(apiBase, data.session_id, status, btn);
      } catch (err) {
        status.textContent = err.message || String(err);
        btn.disabled = false;
      }
    }

    async _complete(apiBase, sessionId, status, btn) {
      try {
        const res = await fetch(`${apiBase}/v1/embed/sessions/${sessionId}/complete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(errorMessage(data, res.status));
        if (data.status === "pending_transcript") {
          status.textContent = "Transcript not ready yet — try again shortly.";
          return;
        }
        status.textContent = data.deduped
          ? "Transcript already saved."
          : `Transcript saved (${data.context_id}).`;
      } catch (err) {
        status.textContent = `Call ended; transcript sync: ${err.message || err}`;
      } finally {
        btn.disabled = false;
      }
    }
  }

  if (!customElements.get("aiorg-sdr")) {
    customElements.define("aiorg-sdr", AiorgSdr);
  }
})();

/* flightwall-card: the Flightwall page inside a Home Assistant dashboard.
 *
 *   type: custom:flightwall-card
 *   view: map | dome | scope      what to show between flyovers (default map; scope = never take over the card)
 *   zoom: 12                      map radius in nautical miles (default: map_nm in the config, 12)
 *   kiosk: true                   wall tablet: a tap fires flightwall_dismiss (the blueprint sends the tablet back to
 *                                 its home view) instead of stepping to the next aircraft. On by itself in Kiosk Satellite.
 *   aspect_ratio: 16/10           when not in a panel view (a panel view fills the screen); 10/16 for the portrait layout
 *   page: history                 the time-lapse page instead of the live board
 *
 * The page is served by the integration through Home Assistant itself. The card establishes a short-lived cookie
 * via an authenticated HTTP request, so it works wherever this dashboard works (https, remote access) with no extra
 * setup. Shipped with the integration, which loads it by itself: no dashboard resource to add. */
const VERSION = '0.2.0';
const SESSION_MS = 600000, RENEW_MS = 120000, RETRY_MS = 30000;     // SESSION_MS: SESSION_TTL in view.py
const PREF_KEY = 'flightwall.history_preferences';
const validPreferences = value => value === null || (Array.isArray(value) && value.length <= 32 &&
  value.every(id => typeof id === 'string' && id.length <= 64));

class FlightwallCard extends HTMLElement {
  static getStubConfig() { return { view: 'map' }; }

  setConfig(c) {
    if (c.view && !['map', 'dome', 'scope'].includes(c.view)) throw new Error('view must be map, dome or scope');
    const old = this._c ? JSON.stringify(this._c) : null;
    this._c = { ...(c || {}) };
    if (old !== null && old !== JSON.stringify(this._c)) { this._url = null; this._load(); }
    this._size();
  }

  set hass(h) {
    const back = this._hass && this._hass.connected === false && h.connected;
    this._hass = h;
    if (!this._built) this._build();
    else if (back) this._load();      // Home Assistant may have restarted, and page sessions don't outlive it
  }
  set layout(v) { this._panel = v === 'panel'; this._grid = v === 'grid'; this._size(); }
  set isPanel(v) { this._panel = !!v; this._size(); }
  getCardSize() { return 8; }
  getGridOptions() { return { columns: 'full', rows: 8, min_rows: 4 }; }

  connectedCallback() {
    if (!this._onVisible) {           // a tablet that slept: don't leave the board waiting for the next renewal
      this._onVisible = () => { if (!document.hidden && Date.now() - this._renewedAt >= RENEW_MS) this._load(); };
      document.addEventListener('visibilitychange', this._onVisible);
    }
    if (!this._onPreferences) {
      this._onPreferences = e => this._handlePreferences(e);
      window.addEventListener('message', this._onPreferences);
    }
    for (let n = this; n; n = n.parentNode || n.host) if (n.localName === 'hui-panel-view') { this._panel = true; break; }
    this._size();
    if (this._hass && !this._built) this._build();
    else if (this._built && !this._t) this._load();
  }

  _build() {
    this._built = true;
    this.attachShadow({ mode: 'open' }).innerHTML = `<style>
      :host{display:block;height:100%}
      ha-card{position:relative;overflow:hidden;background:#04060a;width:100%;aspect-ratio:var(--fw-ar,16/10);height:var(--fw-h,auto)}
      iframe{position:absolute;inset:0;width:100%;height:100%;border:0;display:block}
      .m{position:absolute;inset:0;display:none;align-items:center;justify-content:center;text-align:center;padding:24px;color:#9aa3b0;font:16px/1.45 var(--paper-font-body1_-_font-family,Roboto,sans-serif)}
      .off iframe{display:none}.off .m{display:flex}</style>
      <ha-card><iframe title="Flights overhead" allow="fullscreen"></iframe><div class="m"></div></ha-card>`;
    this._card = this.shadowRoot.querySelector('ha-card');
    this._frame = this.shadowRoot.querySelector('iframe');
    this._frame.addEventListener('load', () => this._loaded());
    this._size();
    this._load();
  }

  _size() {
    if (!this._card) return;
    const fill = this._panel || this._grid;
    // A panel view fills the window below wherever the card really starts: measured, not assumed, because
    // kiosk setups hide the header (a fixed "100vh minus the header" left a blank band on the wall tablet).
    const h = this._grid ? '100%' : this._panel ? this._panelHeight() : 'auto';
    this._card.style.setProperty('--fw-h', h);
    this._card.style.setProperty('--fw-ar', fill ? 'auto' : String((this._c && this._c.aspect_ratio) || '16/10'));
    if (this._panel && !this._onResize) {
      this._onResize = () => this._size();
      window.addEventListener('resize', this._onResize);
      requestAnimationFrame(() => requestAnimationFrame(this._onResize));   // once the view has laid out
    }
  }

  _panelHeight() {
    if (!this.isConnected) return 'calc(100vh - var(--header-height, 56px) - env(safe-area-inset-top, 0px))';
    const top = Math.max(0, this.getBoundingClientRect().top + (window.scrollY || 0));
    return `${Math.floor(window.innerHeight - Math.min(top, window.innerHeight / 2))}px`;
  }

  disconnectedCallback() {
    if (this._onPreferences) {
      window.removeEventListener('message', this._onPreferences);
      this._onPreferences = null;
    }
    if (this._onResize) { window.removeEventListener('resize', this._onResize); this._onResize = null; }
    if (this._onVisible) { document.removeEventListener('visibilitychange', this._onVisible); this._onVisible = null; }
    clearTimeout(this._t); this._t = null;
    // Back in the page, an iframe loads its address again by itself, and by then the session may have lapsed ("not
    // found"). So it comes back empty, and _load gives it the address once there is a new session.
    if (this._frame) { this._url = null; this._frame.removeAttribute('src'); }
  }

  // The page is HTML; plain text is the server turning the session down (a browser that blocks the cookie, say).
  _loaded() {
    const doc = this._frame.contentDocument;
    if (!this._url || !doc || doc.contentType !== 'text/plain') return;
    this._url = null;
    this._say('The page did not open. Trying again soon.');
    clearTimeout(this._t); this._t = setTimeout(() => this._load(), RETRY_MS);
  }

  _say(message) {
    this._card.classList.add('off');
    this._card.querySelector('.m').textContent = 'Flightwall · ' + message;
  }

  // The iframe never receives HA credentials. Only this card can access the
  // authenticated user's frontend data, and only the history frame can request it.
  async _handlePreferences(e) {
    const frame = this.shadowRoot && this.shadowRoot.querySelector('iframe');
    if (!this.isConnected || !this._hass || !this._c || this._c.page !== 'history' ||
        !frame || e.source !== frame.contentWindow || e.origin !== window.location.origin || !e.data) return;
    const connection = this._hass.connection;
    if (!connection) return;
    const { type, value, id } = e.data;
    const reply = data => {
      if (this.isConnected && this._c.page === 'history' && this._hass.connection === connection &&
          frame.contentWindow === e.source) e.source.postMessage(data, e.origin);
    };
    if (type === 'flightwall/preferences/get') {
      try {
        await this._preferenceWrites;
        const result = await connection.sendMessagePromise({ type: 'frontend/get_user_data', key: PREF_KEY });
        const stored = result.value;
        reply({ type: 'flightwall/preferences/load', ok: true, value: validPreferences(stored) ? stored : null });
      } catch (err) {
        reply({ type: 'flightwall/preferences/load', ok: false });
      }
    } else if (type === 'flightwall/preferences/save' && validPreferences(value) && Number.isSafeInteger(id)) {
      // Serialize rapid edits so that the most recent selection wins.
      const stored = value === null ? null : [...new Set(value)];
      const previous = this._preferenceWrites;
      const write = (async () => {
        try {
          await previous;
          if (!this.isConnected || this._hass.connection !== connection) throw new Error('Disconnected');
          await connection.sendMessagePromise({ type: 'frontend/set_user_data', key: PREF_KEY, value: stored });
          reply({ type: 'flightwall/preferences/saved', id, ok: true });
        } catch (err) {
          reply({ type: 'flightwall/preferences/saved', id, ok: false });
        }
      })();
      this._preferenceWrites = write;
      await write;
    }
  }

  async _load() {
    if (!this._card || !this._hass || !this.isConnected || this._loading) return;
    this._loading = true;
    clearTimeout(this._t);
    this._t = null;
    let delay = RENEW_MS;
    try {
      // HA attaches its own bearer authorization. The response sets an HttpOnly
      // cookie; neither the HA credential nor the page session goes in the iframe URL.
      const r = await this._hass.fetchWithAuth('/api/flightwall/session', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store'
      });
      if (!r.ok) throw new Error(r.status === 404 ? 'Flightwall is not set up' : 'Page session unavailable');
      if (!this.isConnected) return;
      const c = this._c || {}, q = new URLSearchParams();
      if (c.view === 'dome') q.set('quiet', 'dome');
      if (c.view === 'scope') q.set('tier', 'scope');
      if (c.zoom) q.set('zoom', String(c.zoom));
      if (c.kiosk || (c.kiosk !== false && window.kioskSatellite)) q.set('kiosk', '1');
      const url = '/flightwall/' + (c.page === 'history' ? 'history.html' : '') + (q.toString() ? '?' + q : '');
      // A normal renewal never restarts playback. If a suspended browser slept
      // through the cookie's expiry, reload once after it has a new session.
      if (url !== this._url || Date.now() - this._renewedAt >= SESSION_MS) {
        this._url = url;
        this._frame.src = url;
      }
      this._renewedAt = Date.now();
      this._card.classList.remove('off');
    } catch (e) {
      if (!this.isConnected) return;
      // The last session outlives a failed renewal or two (Wi-Fi, a restart): leave the page up until it has lapsed.
      if (!this._url || Date.now() - this._renewedAt >= SESSION_MS) {
        this._url = null;
        this._say((e && e.message) || 'Not available');
      }
      delay = RETRY_MS;
    } finally {
      this._loading = false;
      clearTimeout(this._t);
      if (this.isConnected) this._t = setTimeout(() => this._load(), delay);
    }
  }
}

if (!customElements.get('flightwall-card')) {
  customElements.define('flightwall-card', FlightwallCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: 'flightwall-card', name: 'Flightwall', description: 'Aircraft around home: a map, and a split-flap board when one is overhead', preview: false, documentationURL: 'https://github.com/mthole/flightwall' });
  console.info(`%c FLIGHTWALL-CARD %c ${VERSION} `, 'color:#04060a;background:#ffb547;font-weight:700', 'color:#ffb547;background:#04060a');
}

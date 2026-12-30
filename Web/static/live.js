(function () {
  'use strict';

  // ---- per-page scroll restoration ----
  // Save the user's scroll position keyed by pathname so navigating away and
  // back lands them where they were.
  var scrollKey = 'pg-scroll:' + location.pathname;
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';

  function restoreScroll() {
    var saved = sessionStorage.getItem(scrollKey);
    if (saved === null) return;
    var y = parseInt(saved, 10);
    if (isNaN(y)) return;
    requestAnimationFrame(function () { window.scrollTo(0, y); });
  }
  // Restore on `load` (and re-assert next frame): the per-page fold-restore
  // scripts run on DOMContentLoaded and change page height, so restoring earlier
  // lands at the wrong offset. Skip when a hash anchor owns the scroll.
  function scheduleScrollRestore() {
    if (location.hash) return;
    restoreScroll();
    requestAnimationFrame(restoreScroll);
  }
  if (document.readyState === 'complete') {
    scheduleScrollRestore();
  } else {
    window.addEventListener('load', scheduleScrollRestore);
  }

  function saveScroll() { sessionStorage.setItem(scrollKey, String(window.scrollY)); }
  var scrollDebounce;
  window.addEventListener('scroll', function () {
    clearTimeout(scrollDebounce);
    scrollDebounce = setTimeout(saveScroll, 100);
  }, { passive: true });
  window.addEventListener('beforeunload', saveScroll);
  window.addEventListener('pagehide', saveScroll);

  // ---- live updates via cheap polling ----
  // Twice a second, fetch the project's updated_at. If it has advanced, reload —
  // unless the user is typing in a form or reading a tooltip, in which case
  // defer until they're idle again.
  var POLL_MS = 500;
  var lastSeen = null;
  var pendingReload = false;
  // Set true while a rich tooltip is on screen (see installRichTooltips). A
  // reload mid-hover would tear out the element under the cursor and drop the
  // tooltip, forcing the operator to re-hover — so we treat it as "busy".
  var tooltipVisible = false;

  function isEditing() {
    var el = document.activeElement;
    if (!el) return false;
    if (el.isContentEditable) return true;
    var tag = (el.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
  }

  // An inline editor/menu the operator opened (observations, context, upload,
  // action menu) sets aria-expanded="true" on its toggle. Treat any open panel
  // as "busy" so a live reload never closes it under the operator.
  function hasOpenPanel() {
    return !!document.querySelector('[aria-expanded="true"]');
  }

  function isBusy() { return isEditing() || hasOpenPanel() || tooltipVisible; }

  // "Update waiting" pill: a quiet, non-blocking cue that a fresh update is being
  // held back because the operator is busy (reading a tooltip, editing, a panel
  // open). Without it, a parked mouse looks like nothing is happening. Clicking
  // loads now — though moving the mouse toward it already un-hovers the item and
  // lets the deferred update through. Created lazily so it's safe before <body>.
  var waitingBadge = null;
  function showWaitingBadge() {
    if (!waitingBadge) {
      if (!document.body) return;
      waitingBadge = document.createElement('button');
      waitingBadge.type = 'button';
      waitingBadge.className = 'update-waiting';
      waitingBadge.innerHTML =
        '<span class="update-waiting-dot" aria-hidden="true"></span><span>Update waiting</span>';
      waitingBadge.addEventListener('click', function () {
        pendingReload = false;
        performReload();
      });
      document.body.appendChild(waitingBadge);
    }
    waitingBadge.classList.add('is-visible');
  }
  function hideWaitingBadge() {
    if (waitingBadge) waitingBadge.classList.remove('is-visible');
  }

  function performReload() {
    if (isBusy()) {
      pendingReload = true;
      showWaitingBadge();
      return;
    }
    hideWaitingBadge();
    saveScroll();
    // Mark this reload as agent-update-driven so the fresh page can play the
    // logo roll-off once (see maybeRollLogo). Manual navigation never sets this.
    try { sessionStorage.setItem('sg:rollOnLoad', '1'); } catch (e) { /* ignore */ }
    window.location.reload();
  }

  // ---- header logo: the lone blue tile ----
  // #sg-blue is the blue tile inside the inlined header logo. It plays one
  // one-shot animation (.sg-lift: wiggle → float to the sky → glide back onto
  // its spot), driven by toggling a CSS class. Triggered when a fresh agent
  // update is pulled, and when the operator clicks the tile.
  var ROLL_MIN_GAP_MS = 40000;

  function blueTile() { return document.getElementById('sg-blue'); }

  function playLift() {
    var b = blueTile();
    if (!b) return;
    // Restart cleanly even if it's already animating.
    b.classList.remove('sg-lift');
    void b.getBoundingClientRect(); // force reflow so the animation replays
    b.classList.add('sg-lift');
    b.addEventListener('animationend', function () {
      b.classList.remove('sg-lift');
    }, { once: true });
  }

  // Play the lift once if this page loaded as the result of an agent update,
  // rate-limited to once per 40s so a burst of updates doesn't spin it constantly.
  function maybeLiftLogo() {
    var flagged = null;
    try { flagged = sessionStorage.getItem('sg:rollOnLoad'); } catch (e) { /* ignore */ }
    if (!flagged) return;
    try { sessionStorage.removeItem('sg:rollOnLoad'); } catch (e) { /* ignore */ }

    var now = Date.now();
    var last = 0;
    try { last = parseInt(localStorage.getItem('sg:lastRoll'), 10) || 0; } catch (e) { /* ignore */ }
    if (now - last < ROLL_MIN_GAP_MS) return;

    try { localStorage.setItem('sg:lastRoll', String(now)); } catch (e) { /* ignore */ }
    playLift();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', maybeLiftLogo);
  } else {
    maybeLiftLogo();
  }

  // Clicking the blue tile only plays the animation — it must NOT follow the
  // logo's link. Every other part of the logo is a plain <a href="/"> and still
  // navigates home.
  document.addEventListener('click', function (e) {
    var b = e.target && e.target.closest && e.target.closest('#sg-blue');
    if (!b) return;
    e.preventDefault();   // don't navigate
    e.stopPropagation();
    playLift();
  });

  document.addEventListener('focusout', function () {
    if (!pendingReload) return;
    setTimeout(function () {
      if (isBusy()) return;
      pendingReload = false;
      performReload();
    }, 0);
  });

  function poll() {
    if (document.body.hasAttribute('data-keep')) return;   // a page to read (base.html): never reload it
    // A change was seen earlier but deferred because the operator was busy;
    // retry now that a tick has passed (performReload re-checks and re-defers).
    if (pendingReload) {
      if (!isBusy()) { pendingReload = false; performReload(); }
      return;
    }
    fetch('/project/heartbeat', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        var ts = data.updated_at || 0;
        if (lastSeen === null) {
          lastSeen = ts;
          return;
        }
        if (ts > lastSeen) {
          lastSeen = ts;
          performReload();
        }
      })
      .catch(function () { /* network blip — try again next tick */ });
  }

  // A page that saves something in the background and already shows the result
  // passes the new updated_at here, so its own change doesn't reload it.
  window.sgSeen = function (ts) { if (lastSeen === null || ts > lastSeen) lastSeen = ts; };

  // Don't poll while the tab is hidden; resume when it comes back.
  var pollTimer;
  function startPolling() {
    stopPolling();
    pollTimer = setInterval(poll, POLL_MS);
  }
  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stopPolling(); else { poll(); startPolling(); }
  });
  if (!document.hidden) startPolling();

  // ---- rich tooltips ----
  // Upgrades [data-tooltip] elements to a single floating tooltip that respects
  // newlines and bolds lines that start with `#`. Suppresses the CSS ::after
  // fallback by tagging <body> with `js-tooltips`.
  function installRichTooltips() {
    if (!document.body) return;
    var tip = document.createElement('div');
    tip.className = 'rich-tooltip';
    tip.setAttribute('role', 'tooltip');
    document.body.appendChild(tip);
    document.body.classList.add('js-tooltips');

    var ESC_MAP = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
    function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return ESC_MAP[c]; }); }
    function formatTooltip(text) {
      return String(text).split('\n').map(function (line) {
        var m = line.match(/^\s*(#+)\s*(.*)$/);
        if (m && m[2]) return '<strong>' + esc(m[2]) + '</strong>';
        // Escape first so HTML can't slip in, then turn **inline** into <strong>.
        // Asterisks are not HTML-special so they survive escaping unchanged.
        var escaped = esc(line);
        var bolded = escaped.replace(/\*\*([^*]+?)\*\*/g, '<strong>$1</strong>');
        var italicized = bolded.replace(/\*([^*\n]+?)\*/g, '<em>$1</em>');
        return italicized || '&nbsp;';
      }).join('<br>');
    }

    // A small AI-agent glyph, drawn into each hover card. Trusted constant
    // (no user data), so innerHTML is safe here.
    var AGENT_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="3.1" r="1.05" fill="currentColor" stroke="none"/><path d="M12 4.15v2.35"/><rect x="5.5" y="6.5" width="13" height="11" rx="3.4"/><circle cx="9.5" cy="12.2" r="1.15" fill="currentColor" stroke="none"/><circle cx="14.5" cy="12.2" r="1.15" fill="currentColor" stroke="none"/></svg>';
    // Build one card per agent from a [{alias, role, model, method, path, ts_ms}]
    // list. Every value is set with textContent, so nothing from the data can
    // become markup. The card shows the agent, its role and model, its last request as
    // method + route template (no ids, bodies or tokens), and how long ago.
    function buildCards(list, heading) {
      var frag = document.createDocumentFragment();
      var title = document.createElement('div');
      title.className = 'nav-pop-title';
      title.textContent = heading || 'Active now';
      frag.appendChild(title);
      list.forEach(function (w) {
        // Each card opens the log of its own agent.
        var card = document.createElement(hasLog(w) ? 'a' : 'div');
        card.className = 'nav-pop-card';
        if (hasLog(w)) card.href = logUrl(w);
        var icon = document.createElement('span');
        icon.innerHTML = AGENT_SVG;
        card.appendChild(icon.firstChild);
        var body = document.createElement('div');
        var alias = document.createElement('div');
        alias.className = 'nav-pop-alias';
        alias.textContent = w && w.alias ? String(w.alias) : 'agent';
        // planner, worker or oracle. An agent that sends no role is a general
        // one; "op" is the human operator in the Web UI.
        var roleName = (w && w.role) ? String(w.role) : (w && w.alias === 'op' ? 'operator' : 'general');
        var role = document.createElement('span');
        role.className = 'nav-pop-role';
        role.setAttribute('data-role', roleName);
        role.textContent = roleName;
        alias.appendChild(role);
        body.appendChild(alias);
        if (w && w.task && typeof w.task === 'string') {
          var task = document.createElement('div');
          task.className = 'nav-pop-task';
          task.textContent = '(' + w.task + ')';
          body.appendChild(task);
        }
        if (w && w.model) {
          var meta = document.createElement('div');
          meta.className = 'nav-pop-meta';
          var code = document.createElement('code');
          code.textContent = String(w.model);
          meta.appendChild(code);
          body.appendChild(meta);
        }
        if (w && w.skills && w.skills.length) {
          var skills = document.createElement('div');
          skills.className = 'nav-pop-meta';
          skills.textContent = 'Skills: ' + w.skills.join(', ');
          body.appendChild(skills);
        }
        var route = document.createElement('div');
        route.className = 'nav-pop-route';
        // "Last request: 2m ago", with the request itself on the line below.
        var agoEl = document.createElement('span');
        agoEl.className = 'nav-pop-ago';
        agoEl.textContent = 'Last request: ' + navLiveAgo(w && w.ts_ms);
        if (w && w.ts_ms) route.appendChild(agoEl);
        var what = (w && (w.method || w.path)) ? ((w.method ? w.method + ' ' : '') + (w.path || '')) : '';
        if (what) {
          var rc = document.createElement('code');
          rc.textContent = what;
          route.appendChild(rc);
        }
        body.appendChild(route);
        if (hasLog(w)) {
          var more = document.createElement('div');
          more.className = 'nav-pop-ago nav-pop-more';
          more.textContent = 'Open its log';
          body.appendChild(more);
        }
        card.appendChild(body);
        frag.appendChild(card);
      });
      return frag;
    }

    var hideTimer = null;
    function show(el) {
      var cardsAttr = el.getAttribute('data-cards');
      var text = el.getAttribute('data-tooltip');
      if (!cardsAttr && !text) return;
      clearTimeout(hideTimer);
      tooltipVisible = true;
      var cards = null;
      if (cardsAttr) { try { var p = JSON.parse(cardsAttr); if (p && p.length) cards = p; } catch (e) { cards = null; } }
      if (cards) {
        // Tint the card to match the hovered icon's page colour. The tooltip is
        // at body level, so it can't inherit --link-icon: read the icon's own
        // resolved colour and hand it to the card CSS as --pop-accent.
        var svg = el.querySelector && el.querySelector('svg');
        var accent = svg ? getComputedStyle(svg).color : '';
        if (accent) tip.style.setProperty('--pop-accent', accent);
        else tip.style.removeProperty('--pop-accent');
        tip.innerHTML = '';
        tip.appendChild(buildCards(cards, el.getAttribute('data-cards-title')));
        tip.classList.add('has-cards');
      } else {
        tip.style.removeProperty('--pop-accent');
        tip.classList.remove('has-cards');
        tip.innerHTML = formatTooltip(text);
      }
      // data-tooltip-compact: a small one-line label, centred on its element.
      var compact = el.hasAttribute('data-tooltip-compact');
      tip.classList.toggle('is-compact', compact);
      tip.style.left = '-9999px';
      tip.style.top = '0px';
      tip.setAttribute('data-visible', 'true');
      var rect = el.getBoundingClientRect();
      var tipRect = tip.getBoundingClientRect();
      var top = rect.top + window.scrollY - tipRect.height - 8;
      if (top < window.scrollY + 4) top = rect.bottom + window.scrollY + 8;
      var left = rect.left + window.scrollX;
      if (compact) left += (rect.width - tipRect.width) / 2;
      var maxLeft = window.scrollX + document.documentElement.clientWidth - tipRect.width - 8;
      if (left > maxLeft) left = maxLeft;
      if (left < window.scrollX + 4) left = window.scrollX + 4;
      // In the menu the cards open beside it, so they don't cover the links below.
      var menu = cards && el.closest('.sidebar');
      if (menu && menu.getBoundingClientRect().right + 8 + tipRect.width < document.documentElement.clientWidth) {
        left = rect.right + window.scrollX + 10;
        top = window.scrollY + Math.max(4, Math.min(rect.top - 12, document.documentElement.clientHeight - tipRect.height - 4));
      }
      tip.style.left = left + 'px';
      tip.style.top = top + 'px';
    }
    function hide() {
      clearTimeout(hideTimer);
      // Cards can be clicked: leave time to move the mouse onto them.
      hideTimer = setTimeout(function () {
        tip.setAttribute('data-visible', 'false');
        tooltipVisible = false;
        // A reload deferred while the tooltip was up can run now the operator has
        // looked away — don't make them wait for the next poll tick.
        if (pendingReload && !isBusy()) { pendingReload = false; performReload(); }
      }, tip.classList.contains('has-cards') ? 250 : 60);
    }
    tip.addEventListener('mouseenter', function () { if (tip.classList.contains('has-cards')) clearTimeout(hideTimer); });
    tip.addEventListener('mouseleave', hide);
    function handle(e, fn) {
      // The live-activity icons carry their agent cards on data-cards and no
      // data-tooltip, so match either — otherwise hovering them shows nothing.
      var el = e.target && e.target.closest && e.target.closest('[data-tooltip],[data-cards]');
      if (el) fn(el);
    }
    document.addEventListener('mouseover', function (e) { handle(e, show); });
    document.addEventListener('mouseout', function (e) { handle(e, hide); });
    document.addEventListener('focusin', function (e) { handle(e, show); });
    document.addEventListener('focusout', function (e) { handle(e, hide); });
    window.addEventListener('scroll', hide, { passive: true });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', installRichTooltips);
  } else {
    installRichTooltips();
  }

  // ---- inline runs editors ----
  // A .runs-toggle reveals its sibling .runs-editor (a tiny form to change how
  // many times a phase / check / endpoint runs). Delegated so it works on every
  // page. Capture phase so it fires even when the control sits inside a <summary>
  // (the endpoint card top bar), whose click handler calls stopPropagation to
  // keep the card from toggling. aria-expanded marks it open, so the live-reload
  // poll (hasOpenPanel) won't yank the editor closed while the operator edits.
  document.addEventListener('click', function (e) {
    var toggle = e.target && e.target.closest && e.target.closest('.runs-toggle');
    if (!toggle) return;
    var control = toggle.closest('.runs-control');
    if (!control) return;
    var editor = control.querySelector('.runs-editor');
    if (!editor) return;
    var open = !editor.hidden;
    // Close any other editor that's already open so only one shows at a time.
    closeRunsEditors(editor);
    editor.hidden = open;
    toggle.setAttribute('aria-expanded', String(!open));
    if (!open) {
      var input = editor.querySelector('.runs-input');
      if (input) { input.focus(); input.select(); }
    }
  }, true);

  // Close open runs editors when the operator clicks anywhere outside a
  // .runs-control (the control itself calls stopPropagation, so clicks on the
  // toggle / input / Set button never reach here). `except` keeps the editor
  // being toggled open untouched.
  function closeRunsEditors(except) {
    var editors = document.querySelectorAll('.runs-editor:not([hidden])');
    for (var i = 0; i < editors.length; i++) {
      if (editors[i] === except) continue;
      editors[i].hidden = true;
      var ctrl = editors[i].closest('.runs-control');
      var tog = ctrl && ctrl.querySelector('.runs-toggle');
      if (tog) tog.setAttribute('aria-expanded', 'false');
    }
  }
  document.addEventListener('click', function (e) {
    if (e.target && e.target.closest && e.target.closest('.runs-control')) return;
    closeRunsEditors(null);
  });

  // ---- live presence (nav activity icons) ----
  // The nav marks are rendered by the server on load and kept current here
  // WITHOUT a reload: a light poll of /project/presence brings new activity,
  // and a faster timer animates each icon's glow/fade from the age of its agents'
  // last requests. Server-side presence is in-memory, so a busy agent costs no
  // disk write.
  var BOT_SVG = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="3.1" r="1.05" fill="currentColor" stroke="none"/><path d="M12 4.15v2.35"/><rect x="5.5" y="6.5" width="13" height="11" rx="3.4"/><circle cx="9.5" cy="12.2" r="1.15" fill="currentColor" stroke="none"/><circle cx="14.5" cy="12.2" r="1.15" fill="currentColor" stroke="none"/></svg>';
  var PRESENCE_TARGETS = [
    { section: 'workflow',  sel: '.sidebar nav a[href$="/workflow"]',  link: true },
    { section: 'checklist', sel: '.sidebar nav a[href$="/checklist"]', link: true },
    { section: 'endpoints', sel: '.sidebar nav a[href$="/endpoints"]', link: true },
    { section: 'deepdives', sel: '.sidebar nav a[href$="/deepdives"]', link: true },
    { section: 'oracles',   sel: '.sidebar nav a[href$="/oracles"]',   link: true },
    { section: 'notes',     sel: '.sidebar nav a[href$="/notes"]',     link: true },
    { section: 'findings',  sel: '.sidebar nav a[href$="/findings"]',  link: true }
  ];
  // An agent's icon glows for a minute after each request, then dims over ten minutes and
  // stays that dim. A worker that finished its item fades out (DONE_S in presence.py).
  var GLOW_MS = 60 * 1000, DIM_MS = 10 * 60 * 1000, DIMMEST = 0.35, DONE_MS = 5 * 1000;

  // Clicking an agent's mark opens its log. The operator ("op") has none.
  function hasLog(w) { return !!(w && w.id && w.alias !== 'op'); }
  function logUrl(w) { return '/project/agent-logs?agent=' + encodeURIComponent(w.id); }
  function openLog(e) {
    var mark = e.target && e.target.closest && e.target.closest('.nav-live, .focus-mark');
    if (!mark || (e.type === 'keydown' && e.key !== 'Enter')) return;
    var agents = [];
    try { agents = JSON.parse(mark.getAttribute('data-cards') || '[]').filter(hasLog); } catch (err) { /* no cards */ }
    if (!agents.length) return;
    e.preventDefault();
    e.stopPropagation();
    // Several agents on one page: show all, newest first.
    location.href = agents.length === 1 ? logUrl(agents[0]) : '/project/agent-logs';
  }
  document.addEventListener('click', openLog, true);
  document.addEventListener('keydown', openLog, true);

  // Compact "how long ago". A function declaration, so it's hoisted and the
  // hover-card builder above can call it.
  function navLiveAgo(ms) {
    ms = parseInt(ms || 0, 10);
    if (!ms) return '';
    var s = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (s < 45) return 'just now';
    var m = Math.round(s / 60);
    if (m < 60) return m + 'm ago';
    return Math.round(m / 60) + 'h ago';
  }

  // The server says how long ago each request was; from then on this clock counts.
  // So the two clocks don't have to agree. A finished worker's fade starts when this page
  // first hears of it, so that it is always seen in full.
  var fadeFrom = {};
  function stamped(workers) {
    workers.forEach(function (w) {
      if (w.done) {
        var key = w.id + ' ' + w.ts_ms;
        w.fade_from = fadeFrom[key] = fadeFrom[key] || Date.now();
      }
      if (w.age_ms !== undefined) { w.ts_ms = Date.now() - w.age_ms; delete w.age_ms; }
    });
    return workers;
  }
  // How visible an agent is: 1 glows, below that it is dimmed, 0 is gone.
  function freshness(w) {
    var now = Date.now();
    if (w.fade_from) return Math.max(0, 1 - (now - w.fade_from) / DONE_MS);
    var quiet = now - (w.ts_ms || 0) - GLOW_MS;
    return quiet <= 0 ? 1 : Math.max(DIMMEST, 1 - (1 - DIMMEST) * quiet / (DIM_MS - GLOW_MS));
  }
  function decayOne(el) {
    var workers = [];
    try { workers = JSON.parse(el.getAttribute('data-cards') || '[]'); } catch (e) { /* no cards */ }
    var live = workers.filter(function (w) { return freshness(w) > 0; });
    if (live.length < workers.length && !tooltipVisible) {
      if (live.length) {
        var next = makeNavLive(live);
        el.parentNode.replaceChild(next, el);
        el = next;
      } else {
        el.parentNode.classList.remove('is-live');
        el.parentNode.removeChild(el);
        return;
      }
    }
    var top = Math.max.apply(null, live.map(freshness).concat(0));
    el.classList.toggle('is-fresh', top === 1);
    el.style.opacity = top === 1 ? '' : top.toFixed(3);
  }
  function decayPresence() {
    document.querySelectorAll('.nav-live').forEach(decayOne);
  }

  function makeNavLive(workers) {
    var span = document.createElement('span');
    span.className = 'nav-live' + (workers.length > 1 ? ' is-multi' : '');
    span.setAttribute('tabindex', '0');
    span.setAttribute('role', 'img');
    span.setAttribute('aria-label', workers.length + ' agent' + (workers.length > 1 ? 's' : '') + ' here');
    span.setAttribute('data-cards', JSON.stringify(workers));
    if (workers.length > 1) {
      var ghost = document.createElement('span');
      ghost.className = 'nav-live-ghost';
      ghost.setAttribute('aria-hidden', 'true');
      ghost.innerHTML = BOT_SVG;
      span.appendChild(ghost);
    }
    var main = document.createElement('span');
    main.className = 'nav-live-main';
    main.innerHTML = BOT_SVG;
    span.appendChild(main);
    return span;
  }
  function applyPresence(sections) {
    PRESENCE_TARGETS.forEach(function (t) {
      var container = document.querySelector(t.sel);
      if (!container) return;
      var workers = stamped((sections && sections[t.section]) || []);
      var existing = container.querySelector('.nav-live');
      if (existing && existing.parentNode !== container) existing = null;
      if (!workers.length) {
        if (existing) existing.parentNode.removeChild(existing);
        if (t.link) container.classList.remove('is-live');
        return;
      }
      var live = makeNavLive(workers);
      if (existing) container.replaceChild(live, existing);
      else container.appendChild(live);
      if (t.link) container.classList.add('is-live');
    });
    decayPresence();
  }
  function pollPresence() {
    if (tooltipVisible) return; // don't swap an element out from under a hover
    fetch('/project/presence', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && d.loaded) applyPresence(d.sections || {}); })
      .catch(function () {});
  }

  // ---- links to an item ----
  // A link like /checklist#check-x may point into closed folds: open them, then
  // go there. After `load`, so the pages' own fold-restore scripts are done.
  window.addEventListener('load', function () {
    var id = location.hash.slice(1);
    var el = id && document.getElementById(id);
    if (!el) return;
    for (var d = el.closest('details'); d; d = d.parentElement && d.parentElement.closest('details')) d.open = true;
    requestAnimationFrame(function () { el.scrollIntoView({ block: el.offsetHeight > innerHeight / 2 ? 'start' : 'center' }); });
  });

  // ---- top bar edge ----
  // The phase bar gets its edge (style.css) only while content is beneath it.
  var phaseBar = document.querySelector('.phase-bar');
  if (phaseBar) {
    var markScrolled = function () { phaseBar.classList.toggle('is-scrolled', window.scrollY > 4); };
    window.addEventListener('scroll', markScrolled, { passive: true });
    markScrolled();
  }

  document.querySelectorAll('.nav-live').forEach(function (el) {
    try { el.setAttribute('data-cards', JSON.stringify(stamped(JSON.parse(el.getAttribute('data-cards'))))); } catch (e) { /* no cards */ }
  });
  decayPresence();
  setInterval(decayPresence, 1000);
  setInterval(pollPresence, 5000);
  window.addEventListener('pageshow', function (e) { if (e.persisted) pollPresence(); });
})();

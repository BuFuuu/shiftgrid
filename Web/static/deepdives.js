/* Deepdives page: status filter, "New deepdive" dialog, open cards that survive
 * live reloads, and the graph edges.
 *
 * Each graph is laid out by the server as columns of nodes (origin -> intents
 * -> facts -> goal); this script only draws the connecting curves into the
 * graph's <svg>, measured from the rendered nodes, and redraws them when a card
 * opens or the window resizes. Hovering a node lights up its lineage (what it
 * grew from and what grew out of it), which keeps big graphs readable.
 *
 * The operator works an active deepdive like an agent: clicking a fact (or the
 * origin) adds an intent growing from it, clicking an open intent records what
 * it found, clicking the goal completes the deepdive; the action bar below the
 * graph does the same without a selection.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var OPEN_KEY = 'dd-open-cards';
  var SCROLL_KEY = 'dd-graph-scroll';
  var VIEW_KEY = 'dd-graph-view';

  // ------------------------------------------------------------ status filter
  var toolbar = document.querySelector('.deepdives-toolbar');
  var cards = Array.prototype.slice.call(document.querySelectorAll('.deepdive-card'));
  if (toolbar) {
    var stats = Array.prototype.slice.call(toolbar.querySelectorAll('.check-filter-stat[data-status]'));
    var selected = {};
    var apply = function () {
      var on = stats.filter(function (s) { return selected[s.dataset.status]; })
                    .map(function (s) { return s.dataset.status; });
      cards.forEach(function (c) {
        c.hidden = on.length > 0 && on.indexOf(c.dataset.status) === -1;
      });
    };
    var toggle = function (stat) {
      var s = stat.dataset.status;
      selected[s] = !selected[s];
      stat.classList.toggle('filtered', selected[s]);
      stat.setAttribute('aria-pressed', selected[s] ? 'true' : 'false');
      apply();
    };
    stats.forEach(function (stat) {
      stat.addEventListener('click', function () { toggle(stat); });
      stat.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(stat); }
      });
    });
  }

  // ------------------------------------------------------- new-deepdive dialog
  var createBtn = document.getElementById('add-deepdive-btn');
  var createModal = document.getElementById('add-deepdive-modal');
  var createClose = document.getElementById('add-deepdive-close');
  if (createBtn && createModal) {
    var showCreate = function () {
      createModal.hidden = false;
      var first = createModal.querySelector('input, textarea');
      if (first) first.focus();
    };
    var hideCreate = function () { createModal.hidden = true; };
    createBtn.addEventListener('click', showCreate);
    if (createClose) createClose.addEventListener('click', hideCreate);
    createModal.addEventListener('click', function (e) { if (e.target === createModal) hideCreate(); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !createModal.hidden) hideCreate(); });
  }

  // ------------------------------------------------------------------ edges
  function rel(el, box) {
    var r = el.getBoundingClientRect();
    return {
      left: r.left - box.left, right: r.right - box.left,
      top: r.top - box.top, mid: r.top - box.top + r.height / 2
    };
  }

  function arrowHead(x, y, kind) {
    var head = document.createElementNS(SVG_NS, 'path');
    head.setAttribute('d', 'M' + x + ' ' + y + 'l-6 -3.5v7z');
    head.setAttribute('class', 'dd-edge-head' + (kind === 'proves' ? ' is-proves' : ''));
    return head;
  }

  function drawGraph(graph) {
    var svg = graph.querySelector('.dd-graph-edges');
    var dataEl = graph.querySelector('.dd-graph-data');
    var cols = graph.querySelector('.dd-graph-cols');
    if (!svg || !dataEl || !cols || !graph.offsetParent) return;  // folded: nothing to measure
    var edges;
    try { edges = JSON.parse(dataEl.textContent || '[]'); } catch (e) { return; }

    // The svg spans the whole scrollable content and moves with it.
    var box = cols.getBoundingClientRect();
    svg.setAttribute('width', cols.scrollWidth);
    svg.setAttribute('height', cols.scrollHeight);
    svg.style.left = cols.offsetLeft + 'px';
    svg.style.top = cols.offsetTop + 'px';
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    var nodes = {};
    graph.querySelectorAll('[data-node]').forEach(function (n) { nodes[n.getAttribute('data-node')] = n; });

    edges.forEach(function (e) {
      var a = nodes[e.from], b = nodes[e.to];
      if (!a || !b || a.hidden || b.hidden) return;
      var p = rel(a, box), q = rel(b, box);
      var x1 = p.right, y1 = p.mid, x2 = q.left - 1, y2 = q.mid;
      var dx = Math.max(18, (x2 - x1) / 2);
      var path = document.createElementNS(SVG_NS, 'path');
      path.setAttribute('data-from', e.from);
      path.setAttribute('data-to', e.to);
      path.setAttribute('d', 'M' + x1 + ' ' + y1 + 'C' + (x1 + dx) + ' ' + y1 + ' ' + (x2 - dx) + ' ' + y2 + ' ' + (x2 - 5) + ' ' + y2);
      var muted = /\bis-(dropped|replaced)\b/.test(a.className + ' ' + b.className);
      path.setAttribute('class', 'dd-edge dd-edge-' + e.kind + (muted ? ' is-muted' : ''));
      svg.appendChild(path);
      var head = arrowHead(x2, y2, e.kind);
      head.setAttribute('data-from', e.from);
      head.setAttribute('data-to', e.to);
      if (muted) head.setAttribute('class', head.getAttribute('class') + ' is-muted');
      svg.appendChild(head);
    });
  }

  // ------------------------------------------------------- lineage on hover
  function lineage(graph, key) {
    var edges;
    try { edges = JSON.parse(graph.querySelector('.dd-graph-data').textContent || '[]'); } catch (e) { edges = []; }
    var lit = {};
    lit[key] = true;
    var walk = function (from, to) {
      var stack = [key];
      while (stack.length) {
        var k = stack.pop();
        edges.forEach(function (e) {
          if (e[from] === k && !lit[e[to]]) { lit[e[to]] = true; stack.push(e[to]); }
        });
      }
    };
    walk('to', 'from');   // ancestors
    walk('from', 'to');   // descendants
    return lit;
  }
  function trace(graph, key) {
    var lit = key ? lineage(graph, key) : null;
    graph.classList.toggle('is-tracing', !!lit);
    graph.querySelectorAll('[data-node]').forEach(function (n) {
      n.classList.toggle('is-lit', !!lit && !!lit[n.getAttribute('data-node')]);
    });
    graph.querySelectorAll('.dd-graph-edges [data-from]').forEach(function (el) {
      var on = !!lit && lit[el.getAttribute('data-from')] && lit[el.getAttribute('data-to')];
      el.classList.toggle('is-lit', !!on);
    });
  }
  document.querySelectorAll('.dd-graph').forEach(function (graph) {
    graph.querySelectorAll('[data-node]').forEach(function (n) {
      n.addEventListener('mouseenter', function () { trace(graph, n.getAttribute('data-node')); });
      n.addEventListener('mouseleave', function () { trace(graph, null); });
    });
  });

  // --------------------------------------------------------------- view bar
  // "Path to goal" (complete) keeps only what leads to the proof; "Open work"
  // (active) keeps only the chains leading to intents still being worked on.
  // "Hide dropped" / "Hide unexplored" take out dead and fact-less intents.
  function views() {
    try { return JSON.parse(sessionStorage.getItem(VIEW_KEY) || '{}'); } catch (e) { return {}; }
  }
  function graphEdges(graph) {
    try { return JSON.parse(graph.querySelector('.dd-graph-data').textContent || '[]'); } catch (e) { return []; }
  }
  function ancestorsOf(edges, keys) {
    var keep = {};
    var stack = keys.slice();
    keys.forEach(function (k) { keep[k] = true; });
    while (stack.length) {
      var k = stack.pop();
      edges.forEach(function (e) {
        if (e.to === k && !keep[e.from]) { keep[e.from] = true; stack.push(e.from); }
      });
    }
    return keep;
  }
  function applyView(card) {
    var graph = card.querySelector('.dd-graph');
    var bar = card.querySelector('.dd-graph-bar');
    if (!graph || !bar) return;
    var state = views()[card.id] || { view: 'all', hide: [] };
    if (!bar.querySelector('[data-view="' + state.view + '"]')) state.view = 'all';
    bar.querySelectorAll('[data-view]').forEach(function (b) {
      var on = b.getAttribute('data-view') === state.view;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    bar.querySelectorAll('[data-hide]').forEach(function (b) {
      b.setAttribute('aria-pressed', state.hide.indexOf(b.getAttribute('data-hide')) !== -1 ? 'true' : 'false');
    });

    var edges = graphEdges(graph);
    var nodes = Array.prototype.slice.call(graph.querySelectorAll('[data-node]'));
    var keep = null;
    if (state.view === 'proof') keep = ancestorsOf(edges, ['goal']);
    if (state.view === 'open') {
      var live = nodes.filter(function (n) { return /\bis-(open|focused)\b/.test(n.className) && n.classList.contains('dd-node-intent'); })
                      .map(function (n) { return n.getAttribute('data-node'); });
      keep = ancestorsOf(edges, live);
      keep.goal = true;
    }
    var hideDropped = state.hide.indexOf('dropped') !== -1;
    var hideUnexplored = state.hide.indexOf('unexplored') !== -1;
    var hasChildren = {};
    edges.forEach(function (e) { if (e.kind === 'spawns') hasChildren[e.from] = true; });
    nodes.forEach(function (n) {
      var key = n.getAttribute('data-node');
      var hide = !!keep && !keep[key];
      if (hideDropped && n.classList.contains('is-dropped')) hide = true;
      // A replaced fact that something grew from stays: hiding it would orphan its children.
      if (hideDropped && n.classList.contains('is-replaced') && !hasChildren[key]) hide = true;
      if (hideUnexplored && n.classList.contains('dd-node-intent') && /\bis-(open|focused)\b/.test(n.className)) hide = true;
      n.hidden = hide;
    });
    graph.querySelectorAll('.dd-col').forEach(function (col) {
      col.hidden = !col.querySelector('[data-node]:not([hidden])');
    });
    drawGraph(graph);
  }
  function saveView(card, change) {
    var all = views();
    var state = all[card.id] || { view: 'all', hide: [] };
    change(state);
    all[card.id] = state;
    try { sessionStorage.setItem(VIEW_KEY, JSON.stringify(all)); } catch (e) { /* storage unavailable */ }
    applyView(card);
  }
  cards.forEach(function (card) {
    var bar = card.querySelector('.dd-graph-bar');
    if (!bar) return;
    bar.querySelectorAll('[data-view]').forEach(function (b) {
      b.addEventListener('click', function () {
        saveView(card, function (st) { st.view = b.getAttribute('data-view'); });
      });
    });
    bar.querySelectorAll('[data-hide]').forEach(function (b) {
      b.addEventListener('click', function () {
        var what = b.getAttribute('data-hide');
        saveView(card, function (st) {
          var i = st.hide.indexOf(what);
          if (i === -1) st.hide.push(what); else st.hide.splice(i, 1);
        });
      });
    });
    applyView(card);
  });

  // ------------------------------------------------- working the graph (operator)
  var openDialog = null;
  var openTrigger = null;

  function cardData(card) {
    var el = card.querySelector('.dd-data');
    try { return JSON.parse(el.textContent || '{}'); } catch (e) { return {}; }
  }
  function fill(template, d, i) {
    return template.replace('__D__', encodeURIComponent(d)).replace('__I__', encodeURIComponent(i || ''));
  }
  function factList(box, facts, name, checked) {
    box.textContent = '';
    if (!facts.length) {
      var none = document.createElement('div');
      none.className = 'muted small dd-pick-empty';
      none.textContent = 'No facts yet.';
      box.appendChild(none);
      return;
    }
    // Newest first: recent facts are the ones usually built on or used as proof.
    facts.slice().reverse().forEach(function (f) {
      var row = document.createElement('label');
      row.className = 'dd-pick-item';
      var box2 = document.createElement('input');
      box2.type = 'checkbox';
      box2.name = name;
      box2.value = f.id;
      box2.checked = checked.indexOf(f.id) !== -1;
      var id = document.createElement('span');
      id.className = 'dd-node-id';
      id.textContent = f.id;
      var text = document.createElement('span');
      text.className = 'dd-pick-text';
      text.textContent = f.text;
      row.appendChild(box2); row.appendChild(id); row.appendChild(text);
      box.appendChild(row);
    });
    var picked = box.querySelector('input:checked');
    if (picked) requestAnimationFrame(function () {
      box.scrollTop = picked.closest('.dd-pick-item').offsetTop - box.offsetTop - 4;
    });
  }
  function showDialog(modal, trigger) {
    closeDialog();
    modal.hidden = false;
    openDialog = modal;
    // Marks the page as busy for live.js, so an agent's update doesn't reload
    // the page under the open dialog.
    openTrigger = trigger || null;
    if (openTrigger) openTrigger.setAttribute('aria-expanded', 'true');
    var first = modal.querySelector('input[type=text], textarea');
    if (first) first.focus();
  }
  function closeDialog() {
    if (!openDialog) return;
    openDialog.hidden = true;
    openDialog = null;
    if (openTrigger) openTrigger.setAttribute('aria-expanded', 'false');
    openTrigger = null;
  }
  document.querySelectorAll('.dd-modal').forEach(function (modal) {
    modal.addEventListener('click', function (e) { if (e.target === modal) closeDialog(); });
    modal.querySelectorAll('[data-dd-close]').forEach(function (b) { b.addEventListener('click', closeDialog); });
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeDialog(); });

  function resetForms(modal) {
    modal.querySelectorAll('form').forEach(function (f) { f.reset(); });
    modal.querySelectorAll('details.dd-pick').forEach(function (d) { d.open = false; });
  }

  var dialogs = {
    intent: function (card, data, factId, trigger) {
      var m = document.getElementById('dd-intent-modal');
      resetForms(m);
      m.querySelector('form').action = fill(m.dataset.action, data.id);
      m.querySelector('[data-dd-sub]').textContent = data.title;
      factList(m.querySelector('[data-dd-facts]'), data.facts, 'from_facts', factId ? [factId] : []);
      showDialog(m, trigger);
    },
    explore: function (card, data, intentId, trigger) {
      var m = document.getElementById('dd-explore-modal');
      var intent = (data.intents || {})[intentId];
      if (!intent) return;
      resetForms(m);
      m.querySelector('[data-dd-main]').action = fill(m.dataset.action, data.id, intentId);
      m.querySelector('#dd-explore-title').textContent = 'Intent ' + intentId;
      var sub = m.querySelector('[data-dd-sub]');
      sub.textContent = intent.title + (intent.status === 'focused' && intent.by ? ' — being explored by ' + intent.by : '');
      var sel = m.querySelector('[data-dd-replaces]');
      while (sel.options.length > 1) sel.remove(1);
      data.facts.forEach(function (f) {
        var o = document.createElement('option');
        o.value = f.id;
        o.textContent = f.id + ' · ' + (f.text.length > 70 ? f.text.slice(0, 70) + '…' : f.text);
        sel.appendChild(o);
      });
      var drop = m.querySelector('[data-dd-drop]');
      var release = m.querySelector('[data-dd-release]');
      drop.action = fill(m.dataset.drop, data.id, intentId);
      release.action = fill(m.dataset.release, data.id, intentId);
      drop.hidden = intent.status !== 'open';
      release.hidden = intent.status !== 'focused';
      showDialog(m, trigger);
    },
    complete: function (card, data, _x, trigger) {
      var m = document.getElementById('dd-complete-modal');
      resetForms(m);
      m.querySelector('form').action = fill(m.dataset.action, data.id);
      m.querySelector('[data-dd-sub]').textContent = data.title;
      factList(m.querySelector('[data-dd-facts]'), data.facts, 'proof_fact_ids', []);
      showDialog(m, trigger);
    },
    plan: function (card, data, _x, trigger) {
      var m = document.getElementById('dd-plan-modal');
      resetForms(m);
      m.querySelector('form').action = fill(m.dataset.action, data.id);
      m.querySelector('[data-dd-sub]').textContent = data.title;
      m.querySelector('textarea[name=plan]').value = data.plan || '';
      showDialog(m, trigger);
    }
  };

  // A proof needs at least one fact: say so before the round trip.
  var completeForm = document.querySelector('#dd-complete-modal form');
  if (completeForm) {
    completeForm.addEventListener('submit', function (e) {
      if (!completeForm.querySelector('input[name=proof_fact_ids]:checked')) {
        e.preventDefault();
        var list = completeForm.querySelector('.dd-pick-list');
        list.classList.add('is-invalid');
        setTimeout(function () { list.classList.remove('is-invalid'); }, 1200);
      }
    });
  }

  cards.forEach(function (card) {
    if (card.dataset.status !== 'active') return;
    card.querySelectorAll('.dd-node.is-actionable').forEach(function (node) {
      node.setAttribute('tabindex', '0');
      node.setAttribute('role', 'button');
      var act = function () {
        var key = node.getAttribute('data-node');
        var kind = node.getAttribute('data-act');
        var data = cardData(card);
        if (kind === 'intent') dialogs.intent(card, data, key === 'origin' ? null : key, node);
        else if (kind === 'explore') dialogs.explore(card, data, key, node);
        else if (kind === 'complete') dialogs.complete(card, data, null, node);
      };
      node.addEventListener('click', function (e) {
        if (e.target.closest('.step-log-btn')) return;  // the log button opens the command log
        act();
      });
      node.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); act(); }
      });
    });
    card.querySelectorAll('[data-dd-action]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        dialogs[btn.getAttribute('data-dd-action')](card, cardData(card), null, btn);
      });
    });
  });

  function drawAll() {
    document.querySelectorAll('.deepdive-card[open] .dd-graph').forEach(drawGraph);
  }

  // --------------------------------------------- graph scroll across reloads
  // A big graph scrolls inside its card. Keep where the operator was looking
  // when live.js reloads the page; a graph opened for the first time starts at
  // its right end, where the work (open intents) is.
  function scrolls() {
    try { return JSON.parse(sessionStorage.getItem(SCROLL_KEY) || '{}'); } catch (e) { return {}; }
  }
  function placeGraph(graph) {
    var card = graph.closest('.deepdive-card');
    if (!card || graph.dataset.placed || !graph.offsetParent) return;
    graph.dataset.placed = '1';
    var saved = scrolls()[card.id];
    if (saved) { graph.scrollLeft = saved[0]; graph.scrollTop = saved[1]; }
    else graph.scrollLeft = graph.scrollWidth;
    var timer;
    graph.addEventListener('scroll', function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        var all = scrolls();
        all[card.id] = [graph.scrollLeft, graph.scrollTop];
        try { sessionStorage.setItem(SCROLL_KEY, JSON.stringify(all)); } catch (e) { /* storage unavailable */ }
      }, 120);
    }, { passive: true });
  }
  function placeAll() {
    document.querySelectorAll('.deepdive-card[open] .dd-graph').forEach(placeGraph);
  }

  // ------------------------------------------------- open cards across reloads
  // Agents change deepdives while the operator watches; live.js reloads the
  // page on every change, so keep the cards the operator opened open.
  function savedOpen() {
    try { return JSON.parse(sessionStorage.getItem(OPEN_KEY) || '[]'); } catch (e) { return []; }
  }
  function saveOpen() {
    var ids = cards.filter(function (c) { return c.open; }).map(function (c) { return c.id; });
    try { sessionStorage.setItem(OPEN_KEY, JSON.stringify(ids)); } catch (e) { /* storage unavailable */ }
  }

  var initial = savedOpen();
  var hash = location.hash ? location.hash.slice(1) : '';
  cards.forEach(function (c) {
    if (initial.indexOf(c.id) !== -1 || c.id === hash) c.open = true;
    c.addEventListener('toggle', function () {
      saveOpen();
      if (c.open) c.querySelectorAll('.dd-graph').forEach(function (g) { drawGraph(g); placeGraph(g); });
    });
  });
  if (hash) {
    var target = document.getElementById(hash);
    if (target) requestAnimationFrame(function () { target.scrollIntoView({ block: 'start' }); });
  }

  var resizeTimer;
  window.addEventListener('resize', function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(drawAll, 80);
  });
  // Fonts change node sizes: draw now, and again once everything has loaded.
  drawAll();
  placeAll();
  window.addEventListener('load', drawAll);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(drawAll);
})();

/* Skriptor site: optional motion and a copy button; loads nothing. */
(() => {
const d = document, h1 = d.querySelector('#hero h1');
if (!(window.IntersectionObserver && window.ResizeObserver)) return;
const OUT = 'cubic-bezier(.16,1,.3,1)', still = matchMedia('(prefers-reduced-motion: reduce)');
const el = (tag, props) => Object.assign(d.createElement(tag), props);
let layer, raf, tm, first = 1;

// 1. The alignment pass: the h1's words, measured in place, marked on a layer.
const align = (play) => {
  layer.textContent = '';
  const f = parseFloat(getComputedStyle(h1).fontSize), o = layer.getBoundingClientRect(),
    r = h1.getBoundingClientRect(), tw = d.createTreeWalker(h1, NodeFilter.SHOW_TEXT),
    g = d.createRange(), at = [], k = [];
  let t = 0;
  play = play && !still.matches && r.top < innerHeight && r.bottom > 0;
  for (let n; (n = tw.nextNode());) {
    for (const m of n.data.matchAll(/\S+/g)) {
      g.setStart(n, m.index);
      g.setEnd(n, m.index + m[0].length);
      // A box per line: a word broken at its soft hyphen has two.
      const qs = [];
      for (const q of g.getClientRects()) {
        const p = qs[qs.length - 1];
        if (p && Math.abs(p.top - q.top) < 1) p.width = q.right - p.left;
        else if (q.width > 1) qs.push(q);
      }
      for (const q of qs) {
        const x = q.left - o.left, y = q.bottom - o.top - .05 * f;
        if (play) at.push(t += 60 + 22 * m[0].length / qs.length), k.push(`translate(${x - .06 * f}px,${y}px) scaleX(${(q.width + .12 * f) / 100})`);
        // Corners between the descenders and the next line's ascenders.
        for (const [c, cx] of [['ap-c', x - .03 * f], ['ap-c ap-r', x + q.width - .11 * f]]) {
          const e = layer.appendChild(el('i', { className: c }));
          Object.assign(e.style, { left: cx + 'px', top: y - .021 * f + 'px' });
          if (play) e.animate([{ transform: 'scale(0)' }, {}], { duration: 420, delay: t, easing: OUT, fill: 'backwards' });
        }
      }
    }
  }
  if (!t) return;
  // The cursor and its rule: n + 2 keyframes.
  const T = t + 300, offset = [0, ...at.map((v) => v / T), 1];
  for (const [c, dy] of [['ap-box', 1.04 * f], ['ap-rule', 1]]) {
    const e = el('i', { className: c }), tf = k.map((v) => `translateY(-${dy}px) ${v}`);
    layer.prepend(e);
    e.animate({ transform: [tf[0], ...tf, tf[tf.length - 1]], opacity: [0, ...k.map(() => 1), 0], offset, easing: OUT }, T);
  }
};
const redo = () => {
  cancelAnimationFrame(raf);
  raf = requestAnimationFrame(() => align(0));
};
if (h1) {
  h1.after(layer = el('div', { className: 'ap' }));
  layer.setAttribute('aria-hidden', 'true');
  void h1.offsetWidth; // lay out, so the fonts load
  Promise.race([d.fonts.ready.then(() => 1), new Promise((ok) => setTimeout(ok, 900, 0))]).then((won) => setTimeout(() => {
    align(won);
    // From now on a new size or font redraws the corners, still.
    const ro = new ResizeObserver(() => (first ? (first = 0) : redo()));
    ro.observe(h1);
    ro.observe(layer);
    d.fonts.onloadingdone = redo;
  }, won ? Math.max(250, 700 - performance.now()) : 0));
}

// 2. Below the fold: rise once, in time, when in view.
if (!still.matches) {
  const io = new IntersectionObserver((es) => {
    for (const e of es) if (e.isIntersecting) io.unobserve(e.target), e.target.classList.add('in');
  }, { rootMargin: '0px 0px -8% 0px' });
  for (const e of d.querySelectorAll('[data-rv], [data-rv-list] > *')) {
    if (e.getBoundingClientRect().top < innerHeight) continue;
    e.style.setProperty('--i', [...e.parentNode.children].indexOf(e) % 4);
    e.classList.add('rv');
    io.observe(e);
  }
}
still.onchange = () => {
  for (const a of d.getAnimations()) a.finish();
  for (const e of d.querySelectorAll('.rv')) e.classList.add('in');
};

// 3. Copy the commands, not their comments (zsh may run those); labels in the page's language.
const pre = d.querySelector('pre[data-copy]'), cb = navigator.clipboard;
if (pre && cb) {
  const l = pre.dataset, b = el('button', { type: 'button', className: 'copy', textContent: l.copy }),
    st = el('span', { className: 'visually-hidden' }), say = (s) => {
      b.textContent = st.textContent = s;
      clearTimeout(tm);
      tm = setTimeout(() => { b.textContent = l.copy; st.textContent = ''; }, 2400);
    };
  b.onclick = () => cb.writeText(pre.textContent.replace(/ *#.*$/gm, '')).then(() => say(l.copied), () => say(l.copyFailed));
  st.setAttribute('role', 'status');
  pre.before(b);
  pre.after(st);
}
})();

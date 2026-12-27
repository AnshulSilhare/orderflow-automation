// Light or dark theme. Loaded in <head>, so the page does not flash in the wrong colours.
const root = document.documentElement;
const save = (theme) => { try { localStorage.setItem('orderflow-theme', theme); } catch (_) { /* lasts for this page only */ } };
try { root.dataset.theme = localStorage.getItem('orderflow-theme') || 'light'; } catch (_) { /* stays light */ }

// The bar of a phone browser gets the colour of the top bar.
const paint = () => document.querySelector('[name="theme-color"]').setAttribute('content', getComputedStyle(root).getPropertyValue('--nav').trim());
paint();
// Without this an iPhone does not show the pressed colour of the style.
document.addEventListener('touchstart', () => {}, { passive: true });

document.addEventListener('DOMContentLoaded', () => {
  const button = document.getElementById('theme');
  const label = () => {
    const other = root.dataset.theme === 'dark' ? 'Light' : 'Dark';
    button.querySelector('span').textContent = `${other} theme`;
    button.setAttribute('aria-label', `${other} theme`);
  };
  label();
  button.onclick = () => {
    root.classList.add('switching');
    root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
    root.offsetHeight; // applies the new colours before the fades come back
    root.classList.remove('switching');
    save(root.dataset.theme);
    paint();
    label();
  };

  document.getElementById('print')?.addEventListener('click', () => window.print());

  // Order page: all details are open on a wide screen. On a small one there is a short summary, and a button opens the rest.
  const details = document.querySelector('.details > details');
  const wide = window.matchMedia('(min-width: 961px)');
  const fit = () => { if (details) details.open = wide.matches; };
  fit();
  wide.addEventListener('change', fit);

  // A second click on the same button is not sent. The server also checks this, so it is only a comfort.
  const forms = document.querySelectorAll('.todo form, .reset form, .start');
  // The pressed button says that the app is working, because an AI answer can take some seconds.
  forms.forEach((form) => form.addEventListener('submit', (event) => {
    if (form.dataset.sent) { event.preventDefault(); return; }
    form.dataset.sent = 'yes';
    event.submitter?.classList.add('busy');
  }));
  window.addEventListener('pageshow', () => forms.forEach((form) => { // after the Back button
    delete form.dataset.sent;
    form.querySelector('.busy')?.classList.remove('busy');
  }));

  // An opened part that does not fit on the screen moves up, until its end or its first line is at the edge.
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  document.querySelectorAll('main details > summary').forEach((summary) => summary.addEventListener('click', () => {
    const part = summary.parentElement;
    if (part.open) { // it is closing: a movement that is still going on stops here
      window.scrollTo({ top: window.scrollY, behavior: 'instant' });
      return;
    }
    requestAnimationFrame(() => {
      if (!part.open) return; // closed again at once
      const box = part.getBoundingClientRect();
      const hidden = box.bottom + 16 - window.innerHeight;
      if (hidden > 0) window.scrollBy({ top: Math.min(hidden, box.top - 16), behavior: calm.matches ? 'instant' : 'smooth' });
    });
  }));
});

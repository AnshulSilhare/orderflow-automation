// Light or dark theme. Loaded in <head>, so the page does not flash in the wrong colours.
const root = document.documentElement;
const save = (theme) => { try { localStorage.setItem('orderflow-theme', theme); } catch (_) { /* lasts for this page only */ } };
try { root.dataset.theme = localStorage.getItem('orderflow-theme') || 'light'; } catch (_) { /* stays light */ }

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
});

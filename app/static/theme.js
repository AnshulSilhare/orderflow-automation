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
});

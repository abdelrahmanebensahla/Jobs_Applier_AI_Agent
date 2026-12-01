// A dropdown drawn by script, as React Select draws it on Greenhouse: an input with role=combobox inside a "control" that
// shows the choice, and options that exist only while the menu is open. Typing filters them; Enter picks the first one shown.
document.querySelectorAll('[data-options]').forEach(control => {
  const input = control.querySelector('input[role=combobox]');
  const shown = control.querySelector('.select__single-value');
  const kept = control.querySelector('input[type=hidden]');
  const options = control.dataset.options.split('|');
  let menu = null;
  const close = () => { if (menu) { menu.remove(); menu = null; } };
  const open = () => {
    close();
    menu = document.createElement('div');
    menu.setAttribute('role', 'listbox');
    const typed = input.value.toLowerCase();
    options.filter(o => o.toLowerCase().includes(typed)).forEach(o => {
      const option = document.createElement('div');
      option.setAttribute('role', 'option');
      option.textContent = o;
      option.addEventListener('mousedown', () => pick(o));
      menu.appendChild(option);
    });
    control.appendChild(menu);
  };
  const pick = o => { shown.textContent = o; kept.value = o; input.value = ''; close(); };
  input.addEventListener('click', open);
  input.addEventListener('input', open);
  input.addEventListener('keydown', event => {
    if (event.key === 'Escape') close();
    if (event.key === 'Enter' && menu && menu.firstChild) { event.preventDefault(); pick(menu.firstChild.textContent); }
  });
});

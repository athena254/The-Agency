/*
  Minimal shopping list used by the C06 browser journey.

  Items persist in localStorage under one key; rendering is plain DOM.
  Toggling complete updates the row in place so keyboard focus survives.
*/
(() => {
  'use strict';

  const STORAGE_KEY = 'forge-c06-shopping-list';
  const form = document.getElementById('add-form');
  const input = document.getElementById('new-item');
  const list = document.getElementById('items');
  const emptyState = document.getElementById('empty-state');

  let items = load();

  function load() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  function save() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
    } catch {
      /* Storage may be unavailable; the UI still works for this page load. */
    }
  }

  function uniqueId(name) {
    const base = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'item';
    let id = base;
    let suffix = 1;
    while (items.some((item) => item.id === id)) id = `${base}-${++suffix}`;
    return id;
  }

  function render() {
    list.replaceChildren(
      ...items.map((item) => {
        const row = document.createElement('li');
        row.dataset.testid = `item-${item.id}`;
        row.classList.toggle('done', item.done);

        const label = document.createElement('label');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = item.done;
        checkbox.dataset.testid = `complete-${item.id}`;
        checkbox.setAttribute('aria-label', `Mark ${item.name} complete`);
        checkbox.addEventListener('change', () => {
          item.done = checkbox.checked;
          row.classList.toggle('done', item.done);
          save();
        });
        const name = document.createElement('span');
        name.className = 'name';
        name.textContent = item.name;
        label.append(checkbox, name);

        const remove = document.createElement('button');
        remove.type = 'button';
        remove.textContent = 'Delete';
        remove.dataset.testid = `delete-${item.id}`;
        remove.setAttribute('aria-label', `Delete ${item.name}`);
        remove.addEventListener('click', () => {
          items = items.filter((other) => other.id !== item.id);
          save();
          render();
        });

        row.append(label, remove);
        return row;
      }),
    );
    emptyState.hidden = items.length > 0;
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const name = input.value.trim();
    if (!name) return;
    items.push({ id: uniqueId(name), name, done: false });
    save();
    input.value = '';
    render();
  });

  render();
})();

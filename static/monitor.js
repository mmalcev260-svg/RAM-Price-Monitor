const byId = id => document.getElementById(id);
const form = byId('filters');
const sort = byId('sort');
const results = byId('results');
const status = byId('status');
const sources = byId('sources');
const exportLink = byId('export');
const theme = byId('theme');
const city = byId('city');
let cities = [];
const preference = matchMedia('(prefers-color-scheme: dark)');
function formatPrice(value, currency = 'RUB') {
  return new Intl.NumberFormat('ru-RU', { style: 'currency', currency, currencyDisplay: 'code' }).format(value);
}
const time = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short' });
let selectedTheme;
let currentRequest;

try { selectedTheme = localStorage.getItem('ram-theme'); } catch { /* Optional storage. */ }

function applyTheme() {
  const dark = selectedTheme === 'dark' || (!selectedTheme && preference.matches);
  document.documentElement.dataset.bsTheme = dark ? 'dark' : 'light';
  theme.textContent = dark ? 'Светлая тема' : 'Тёмная тема';
}

theme.onclick = () => {
  selectedTheme = document.documentElement.dataset.bsTheme === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('ram-theme', selectedTheme); } catch { /* Optional storage. */ }
  applyTheme();
};
preference.addEventListener('change', applyTheme);
applyTheme();
if (matchMedia('(max-width: 575px)').matches) form.querySelector('details').open = false;

function element(tag, classes, text = '') {
  const node = document.createElement(tag);
  node.className = classes;
  node.textContent = text;
  return node;
}

function card(offer, matches = [], best = false) {
  const column = element('div', 'col-12 col-md-6 col-xl-4');
  const body = element('article', 'card rounded-4 h-100 p-3');
  const specs = [offer.ddr, offer.form_factor, offer.capacity && offer.capacity + ' ГБ', offer.speed && offer.speed + ' MT/s'];
  if (offer.image_url) {
    const image = element('img', 'offer-image');
    image.alt = '';
    image.loading = 'lazy';
    image.referrerPolicy = 'no-referrer';
    image.addEventListener('error', () => image.remove(), { once: true });
    image.src = offer.image_url;
    body.append(image);
  }
  body.append(
    element('p', 'small text-body-secondary mb-2', [offer.store, offer.region].filter(Boolean).join(' · ')),
    element('h3', 'h6', offer.name),
    element('p', 'small mb-2', specs.filter(Boolean).join(' · ')),
    element('p', 'fs-4 fw-bold mb-2', formatPrice(offer.price, offer.currency))
  );
  if (offer.rate_source) {
    const original = formatPrice(Number(offer.original_price), offer.original_currency);
    const note = element('p', 'small text-body-secondary mb-2', 'Исходная цена: ' + original + ' · ');
    const rate = element('a', 'link-secondary', 'Курс ЦБ РФ на ' + offer.rate_date + (offer.rate_cached ? ' (из кеша)' : ''));
    rate.href = offer.rate_source;
    note.append(rate);
    body.append(note);
  }
  if (best) body.append(element('p', 'badge text-bg-success align-self-start', 'Лучшая цена'));
  const availability = { true: 'В наличии', false: 'Нет в наличии' };
  if (Object.hasOwn(availability, offer.availability)) {
    body.append(element('p', 'small mb-2', availability[offer.availability]));
  }
  if (offer.fetched_at) {
    const label = offer.stale ? 'Данные из кеша' : 'Получено';
    body.append(element('p', 'small text-body-secondary', label + ': ' + time.format(new Date(offer.fetched_at))));
  }
  const actions = element('div', 'd-flex flex-wrap gap-2 mt-auto');
  const shop = element('a', 'btn btn-primary btn-sm', 'В магазин');
  if (offer.url) {
    shop.href = offer.url;
    shop.target = '_blank';
    shop.rel = 'noopener noreferrer';
    actions.append(shop);
  }
  if (matches.length) {
    const compare = element('button', 'btn btn-outline-secondary btn-sm', 'Сравнить');
    compare.onclick = () => {
      const prices = matches.map(match => match.price);
      const minimum = Math.min(...prices);
      const average = prices.reduce((sum, value) => sum + value, 0) / prices.length;
      const metrics = [['Минимум', minimum], ['Средняя', average], ['Максимум', Math.max(...prices)]];
      byId('price-summary').replaceChildren(...metrics.map(([label, amount]) => {
        const cell = element('div', 'col-12 col-sm-4');
        const panel = element('div', 'price-stat');
        panel.append(element('span', 'small text-body-secondary', label), element('strong', 'd-block', formatPrice(amount, offer.currency)));
        cell.append(panel);
        return cell;
      }));
      byId('peers').replaceChildren(...matches.map(match => card(match, [], match.price === minimum)));
      byId('comparison').showModal();
    };
    actions.append(compare);
  }
  body.append(actions);
  column.append(body);
  return column;
}

function groupKey(offer) {
  return offer.comparison_key ? JSON.stringify([offer.region, offer.currency || 'RUB', offer.comparison_key]) : null;
}

function render(offers) {
  const groups = new Map();
  for (const offer of offers) {
    const key = groupKey(offer);
    if (!key) continue;
    if (!groups.has(key)) groups.set(key, []);
    if (offer.availability !== 'false') groups.get(key).push(offer);
  }
  const fragment = document.createDocumentFragment();
  for (const offer of offers) {
    const group = groups.get(groupKey(offer)) || [];
    const comparable = new Set(group.map(peer => peer.store)).size > 1;
    const best = comparable && group.includes(offer) && group.every(peer => offer.price <= peer.price);
    fragment.append(card(offer, comparable ? group : [], best));
  }
  results.replaceChildren(fragment);
}

function restore() {
  const params = new URLSearchParams(location.search);
  for (const field of form.elements) {
    if (!field.name || field.name === 'store') continue;
    const value = params.get(field.name) || (field === city ? 'Омск' : '');
    if (value && ['manufacturer', 'capacity', 'speed'].includes(field.name) &&
        ![...field.options].some(option => option.value === value)) field.add(new Option(value, value));
    field.value = value;
  }
  if (!city.value) city.value = 'Омск';
  if (!sort.value) sort.value = 'price_asc';
  renderStores(params.getAll('store'));
}

function renderStores(selected = []) {
  const stores = cities.find(option => option.name === city.value)?.stores || [];
  byId('stores').replaceChildren(...stores.map(store => {
    const label = element('label', 'store-chip');
    const control = element('input', 'form-check-input m-0');
    control.type = 'checkbox';
    control.name = 'store';
    control.value = store;
    control.checked = selected.includes(store);
    label.append(control, document.createTextNode(store));
    return label;
  }));
  byId('store-status').textContent = stores.length ? 'Без отметок показываются все магазины.' : 'Для города нет настроенных магазинов.';
}

function updateFacets(facets) {
  for (const name of ['manufacturer', 'capacity', 'speed']) {
    const field = form.elements.namedItem(name);
    const current = field.value;
    const defaults = [...field.options].filter(option => option.defaultSelected || option.dataset.initial).map(option => option.value);
    const values = new Set([...defaults, ...(facets[name] || []).map(String), current].filter(Boolean));
    field.replaceChildren(new Option('Любой', ''), ...[...values].map(value => {
      const option = new Option(value, value);
      if (defaults.includes(value)) option.dataset.initial = 'true';
      return option;
    }));
    field.value = current;
  }
}

async function search(updateUrl) {
  const params = new URLSearchParams();
  for (const [name, value] of new FormData(form)) {
    if (value.trim()) params.append(name, value.trim());
  }
  const query = '?' + params;
  if (updateUrl && location.search !== query) history.pushState(null, '', query);
  currentRequest?.abort();
  const request = new AbortController();
  currentRequest = request;
  exportLink.hidden = true;
  sources.replaceChildren();
  byId('last-updated').textContent = '';
  results.replaceChildren();
  results.setAttribute('aria-busy', 'true');
  const spinner = element('span', 'spinner-border spinner-border-sm me-2');
  spinner.setAttribute('aria-hidden', 'true');
  status.replaceChildren(spinner, document.createTextNode('Загружаем предложения…'));
  try {
    const response = await fetch('/api/offers' + query, { signal: request.signal });
    const data = await response.json();
    if (request !== currentRequest) return;
    if (data.last_updated_at) {
      byId('last-updated').textContent = 'Последнее успешное обновление в этой выдаче: ' +
        time.format(new Date(data.last_updated_at));
    }
    updateFacets(data.facets || {});
    const labels = { ok: 'доступен', stale: 'данные из кеша', unavailable: 'недоступен', imported: 'импортированный прайс' };
    for (const source of data.sources || []) {
      const date = source.fetched_at ? ' · ' + time.format(new Date(source.fetched_at)) : '';
      sources.append(element('li', 'list-inline-item border rounded px-2 py-1', source.store + ': ' + labels[source.status] + date));
    }
    if (!response.ok) {
      status.textContent = data.error || 'Не удалось получить предложения.';
    } else if (!data.configured) {
      status.textContent = 'Источники цен пока не настроены.';
    } else if (!data.offers.length) {
      status.textContent = 'По заданным фильтрам ничего не найдено.';
    } else {
      render(data.offers);
      status.textContent = 'Найдено предложений: ' + data.offers.length;
      exportLink.href = '/api/offers.csv' + query;
      exportLink.hidden = false;
    }
  } catch {
    if (request === currentRequest && !request.signal.aborted) {
      status.textContent = 'Не удалось загрузить предложения. Попробуйте ещё раз.';
    }
  } finally {
    if (request === currentRequest) results.removeAttribute('aria-busy');
  }
}

form.onsubmit = event => {
  event.preventDefault();
  search(true);
};
form.onreset = () => setTimeout(() => {
  city.value = 'Омск';
  renderStores();
  search(true);
}, 0);
sort.onchange = () => form.requestSubmit();
city.onchange = () => {
  renderStores();
  form.requestSubmit();
};
byId('stores').addEventListener('change', () => form.requestSubmit());
window.addEventListener('popstate', () => {
  restore();
  search(false);
});
for (const name of ['manufacturer', 'capacity', 'speed']) {
  for (const option of form.elements.namedItem(name).options) option.dataset.initial = 'true';
}

async function loadOptions() {
  try {
    const response = await fetch('/api/options');
    if (!response.ok) throw new Error('options');
    const options = await response.json();
    cities = options.cities;
    city.replaceChildren(...cities.map(option => new Option(option.name, option.name)));
    restore();
    if (options.startup_pending) setTimeout(loadOptions, 2000);
  } catch {
    restore();
    byId('store-status').textContent = 'Не удалось загрузить список городов и магазинов.';
  }
}

async function importRequest(method = 'GET', body, path = '/api/imports') {
  const headers = { 'X-RAM-Import': '1' };
  if (method === 'DELETE') headers['Content-Type'] = 'application/json';
  const response = await fetch(path, { method, headers, body });
  if (response.status === 413) throw new Error('Файл превышает лимит 8 МБ.');
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function showImports(items) {
  byId('import-list').replaceChildren(...items.map(item => {
    const row = element('li', 'list-group-item d-flex justify-content-between gap-2');
    const remove = element('button', 'btn btn-sm btn-outline-danger', 'Удалить');
    remove.type = 'button';
    remove.onclick = () => updateImports('DELETE', JSON.stringify({ name: item.name, region: item.region }));
    row.append(element('span', '', item.name + ' · ' + item.region + ' · ' + item.count), remove);
    return row;
  }));
}

async function updateImports(method, body, path) {
  const feedback = byId('import-status');
  feedback.textContent = 'Обрабатываем прайс…';
  try {
    const data = await importRequest(method, body, path);
    showImports(data.imports);
    await loadOptions();
    if (data.region && [...city.options].some(option => option.value === data.region)) {
      city.value = data.region;
      renderStores();
    }
    search(true);
    feedback.textContent = method === 'POST' ? 'Загружено предложений: ' + data.count : 'Прайс удалён.';
  } catch (error) {
    feedback.textContent = error.message || 'Импорт не удался.';
    byId('import-panel').open = true;
  }
}

for (const id of ['url-import', 'file-import']) {
  byId(id).onsubmit = event => {
    event.preventDefault();
    updateImports('POST', new FormData(event.currentTarget));
  };
}
loadOptions().then(() => search(false));
importRequest().then(data => {
  const panel = byId('import-panel');
  panel.hidden = false;
  const refresh = byId('refresh-prices');
  refresh.hidden = false;
  refresh.onclick = async () => {
    refresh.disabled = true;
    refresh.textContent = 'Обновление…';
    try {
      await updateImports('POST', undefined, '/api/refresh');
    } finally {
      refresh.disabled = false;
      refresh.textContent = 'Обновить цены';
    }
  };
  panel.open = !data.imports.length && !cities.some(option => option.stores.length);
  byId('url-import').elements.url.replaceChildren(...data.official.map(item => new Option(item.name + ' — ' + item.region, item.url)));
  showImports(data.imports);
}).catch(() => { /* Remote deployments omit local import controls. */ });

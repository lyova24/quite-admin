// Diplodoc 5.64 emits desktop markup, but its viewer uses a different tree below
// 769px. Give that renderer the existing article instead of hydrating the wrong tree.
const article = document.querySelector('#root [data-html-id="main"]');
if (document.body.clientWidth < 769 && window.STATIC_CONTENT && article) {
  window.__DATA__.data.html = article.innerHTML;
  window.STATIC_CONTENT = false;
}

const button = document.querySelector('#guide-search-open');
const dialog = document.querySelector('#guide-search');
const input = dialog.querySelector('input');
const results = dialog.querySelector('nav');
const empty = dialog.querySelector('p');
const normalize = text => text.toLowerCase().replaceAll('ё', 'е');
const index = [...results.querySelectorAll('a')].map(link => ({
  link,
  title: normalize(link.querySelector('strong').textContent + ' ' + link.getAttribute('href').split('/').pop().slice(0, -5)),
  text: normalize(link.textContent),
}));

function filter() {
  const words = normalize(input.value.trim()).split(/\s+/);
  const matches = index.filter(({title, text}) => words.every(word => title.includes(word) || text.includes(word)));
  // A named guide should precede other guides that happen to mention its subject.
  const score = item => words.filter(word => item.title.includes(word)).length;
  matches.sort((a, b) => score(b) - score(a));
  results.replaceChildren(...matches.map(item => item.link));
  empty.hidden = matches.length > 0;
  results.scrollTop = 0;
}
function openSearch() {
  dialog.showModal();
  input.select();
}
button.hidden = false;
button.addEventListener('click', openSearch);
dialog.querySelector('button').addEventListener('click', () => dialog.close());
dialog.addEventListener('click', event => {
  if (event.target === dialog || event.target.closest('a')) dialog.close();
});
input.addEventListener('input', filter);
input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing) results.firstElementChild?.click();
  if (event.key === 'ArrowDown') results.firstElementChild?.focus();
});
document.addEventListener('keydown', event => {
  if ((event.metaKey || event.ctrlKey) && event.code === 'KeyK') {
    event.preventDefault();
    openSearch();
  }
});

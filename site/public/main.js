const screens = document.querySelector('.screens');
const preview = document.querySelector('.shot');
const image = preview.querySelector('img');
screens.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  for (const item of screens.querySelectorAll('button')) {
    item.setAttribute('aria-pressed', String(item === button));
  }
  image.alt = button.dataset.alt;
  image.src = preview.href = button.dataset.src;
});
screens.hidden = false;

const options = document.querySelector('.options');
const command = document.querySelector('#command');
const guide = document.querySelector('#setup-guide');
const copy = document.querySelector('#copy');
const statusText = document.querySelector('[role=status]');
const quickstart = guide.href;

function updateCommand() {
  const selected = name => options.querySelector(`input[name="${name}"]:checked`);
  const orm = selected('orm');
  command.textContent = `${selected('installer').value} 'quite-admin[${orm.value},${selected('framework').value}]'`;
  guide.href = orm.dataset.guide || quickstart;
  statusText.textContent = '';
}
options.addEventListener('change', updateCommand);
updateCommand();
options.hidden = false;
let clearMessage;
copy.addEventListener('click', async () => {
  const text = command.textContent;
  try {
    await navigator.clipboard.writeText(text);
    statusText.textContent = copy.dataset.done;
  } catch {
    const range = document.createRange();
    range.selectNodeContents(command);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    statusText.textContent = copy.dataset.manual;
  }
  clearTimeout(clearMessage);
  clearMessage = setTimeout(() => { statusText.textContent = ''; }, 2500);
});
copy.hidden = false;

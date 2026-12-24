const photo = document.querySelector('.photo');
const after = photo.querySelector('.after');
const split = photo.querySelector('.split');
const strength = document.querySelector('.ruler input');
const [name, author] = document.querySelector('.chosen').children;
const folder = after.getAttribute('src').replace(/[^/]*$/, '');
let wanted = 0;
let opening = 0;

/* Phones get the smaller file. */
function picture(look) {
  const image = new Image();
  image.sizes = after.sizes;
  image.srcset = `${folder}${look}-medium.webp 960w, ${folder}${look}.webp 1800w`;
  image.src = `${folder}${look}.webp`;
  return image;
}

function setSplit(value) {
  photo.style.setProperty('--split', value + '%');
}

split.addEventListener('input', () => {
  cancelAnimationFrame(opening);
  setSplit(split.value);
});

strength.addEventListener('input', () => {
  photo.style.setProperty('--strength', strength.value / 100);
  document.querySelector('output').value = strength.value;
});

document.querySelector('.strip').addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button) return;
  const turn = ++wanted;
  for (const other of document.querySelectorAll('.strip button')) other.setAttribute('aria-pressed', other === button);
  name.textContent = button.querySelector('span').textContent;
  author.textContent = button.dataset.by;
  const image = picture(button.dataset.look);
  try { await image.decode(); } catch { return; }
  if (turn === wanted) { after.srcset = image.srcset; after.src = image.src; }
});

// Once on arrival, the line slides in to show that the photo can be compared.
if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
  setSplit(100);
  after.decode().catch(() => {}).then(() => {
    let start;
    opening = requestAnimationFrame(function move(now) {
      start ??= now;
      const t = Math.min(1, (now - start) / 1100);
      setSplit(100 - 50 * (1 - (1 - t) ** 4));
      if (t < 1) opening = requestAnimationFrame(move);
    });
  });
}

// Load the other looks once the page is settled, so that every click is instant.
addEventListener('load', () => setTimeout(() => {
  if (navigator.connection?.saveData) return;
  for (const button of document.querySelectorAll('.strip button')) picture(button.dataset.look);
}, 600));

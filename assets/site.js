document.querySelectorAll('.filters button').forEach(function (button) {
  button.addEventListener('click', function () {
    var kind = button.dataset.kind;
    document.querySelectorAll('.filters button').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
    document.querySelectorAll('section[data-kind]').forEach(function (s) { s.hidden = kind !== 'all' && s.dataset.kind !== kind; });
  });
});
document.querySelectorAll('[data-rail]').forEach(function (wrap) {
  var rail = wrap.querySelector('.rail');
  var buttons = wrap.querySelectorAll('.rail-buttons button');
  function update() {
    var max = rail.scrollWidth - rail.clientWidth - 4;  // a few px of slack for scroll snapping
    buttons[0].disabled = rail.scrollLeft <= 4;
    buttons[1].disabled = rail.scrollLeft >= max;
  }
  buttons.forEach(function (button) {
    button.addEventListener('click', function () {
      rail.scrollBy({ left: Number(button.dataset.dir) * rail.clientWidth * 0.9, behavior: 'smooth' });
    });
  });
  rail.addEventListener('scroll', update, { passive: true });
  window.addEventListener('resize', update);
  update();
});

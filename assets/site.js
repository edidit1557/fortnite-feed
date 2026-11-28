document.querySelectorAll('.filters button').forEach(function (button) {
  button.addEventListener('click', function () {
    var kind = button.dataset.kind;
    document.querySelectorAll('.filters button').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
    document.querySelectorAll('section[data-kind]').forEach(function (s) { s.hidden = kind !== 'all' && s.dataset.kind !== kind; });
  });
});

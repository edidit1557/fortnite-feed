document.querySelectorAll('.filters button').forEach(function (button) {
  button.addEventListener('click', function () {
    var kind = button.dataset.kind;
    document.querySelectorAll('.filters button').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
    document.querySelectorAll('section[data-kind]').forEach(function (s) { s.hidden = kind !== 'all' && s.dataset.kind !== kind; });
  });
});
// Front page: show the updates of one version at a time. Without script every card stays visible.
document.querySelectorAll('[data-versions]').forEach(function (wrap) {
  var chips = wrap.querySelectorAll('.chip');
  var cards = wrap.querySelectorAll('.vlist [data-version]');
  var link = wrap.querySelector('.vlink');
  var current = wrap.querySelector('.vcurrent');
  var count = wrap.querySelector('.vcount');
  function pick(version) {
    if (current) { current.textContent = 'v' + version; }
    chips.forEach(function (c) {
      if (c.dataset.version === version && count) { count.textContent = '업데이트 ' + c.dataset.count + '개'; }
    });
    chips.forEach(function (c) { c.setAttribute('aria-pressed', String(c.dataset.version === version)); });
    cards.forEach(function (c) { c.hidden = c.dataset.version !== version; });
    if (link) {
      link.href = link.dataset.base + 'v' + version + '/';
      link.textContent = 'v' + version + ' 전체 목록 →';
      link.hidden = false;
    }
  }
  chips.forEach(function (c) { c.addEventListener('click', function () { pick(c.dataset.version); }); });
  pick(wrap.dataset.versions);
});

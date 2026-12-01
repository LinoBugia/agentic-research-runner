// arr GUI – page „Actions“ (prototype, research-docs/11 §3.5):
// - the start mask opens at its top again, also after an earlier preview scrolled it down
(function () {
  "use strict";
  const arr = (window.arr = window.arr || {});

  arr.overlayTop = function (id) {
    arr.whenEl("#" + CSS.escape(id) + " .ov-body", (body) => {
      body.scrollTop = 0;
    });
  };
})();

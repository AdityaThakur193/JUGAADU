// DEMO DATA: drawn pictures and made-up clip names, shown until you make or open an edit.
// Nothing here belongs to a real person. [start frame, end frame] at 30 frames a second.
window.DEMO = [[0, 6], [6, 10], [10, 15], [15, 19], [19, 23], [23, 28], [28, 33], [33, 37], [37, 42], [42, 47], [47, 52],
  [52, 57], [57, 62], [62, 66], [66, 70], [70, 116], [116, 161], [161, 206], [206, 251], [251, 302], [302, 345], [345, 390], [390, 489]]
  .map(([a, b], i) => {
    const n = String(i).padStart(2, "0");
    return { sec: (b - a) / 30, name: `demo clip ${i + 1}`, ref: `web/demo/ref${n}.jpg`, my: `web/demo/my${n}.jpg` };
  });

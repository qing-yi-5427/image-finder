(async () => {
  const root = document.querySelector("#gallery");
  try {
    const invoke = window.__TAURI_INTERNALS__.invoke;
    const rows = await invoke("gallery");
    for (const row of rows) {
      const figure = document.createElement("figure");
      const img = new Image();
      const caption = document.createElement("figcaption");
      caption.textContent = row.relativePath;
      const data = await invoke("thumbnail", { id: row.id });
      img.src = URL.createObjectURL(new Blob([data], { type: "image/webp" }));
      await img.decode();
      figure.dataset.id = row.id;
      figure.dataset.favorite = String(row.favorite);
      figure.append(img, caption);
      root.append(figure);
    }
    root.dataset.total = String(rows.length);
  } catch (e) {
    root.textContent = String(e);
    root.dataset.error = "1";
  }
})();

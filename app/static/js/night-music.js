"use strict";

(() => {
  const picker = document.getElementById("night-soundtrack");
  const link = document.getElementById("night-music-link");
  const message = document.getElementById("night-music-message");
  const key = "night-soundtrack";
  const options = [...picker.options].filter(option => option.value.startsWith("https://"));

  function update() {
    let selection = picker.value;
    if (selection === "surprise") {
      selection = options[Math.floor(Math.random() * options.length)].value;
    }
    link.hidden = !selection;
    if (selection) link.href = selection;
    else link.removeAttribute("href");
  }

  try {
    const saved = localStorage.getItem(key);
    if ([...picker.options].some(option => option.value === saved)) picker.value = saved;
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
    message.textContent = "Your browser could not load your music preference.";
  }
  update();
  picker.addEventListener("change", () => {
    update();
    try {
      localStorage.setItem(key, picker.value);
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
      message.textContent = "Your browser could not remember your music preference.";
    }
  });
})();

"use strict";

(() => {
  const skin = document.querySelector("#skin form");
  const retinol = document.querySelector("#retinol form");

  function setMessage(control, message) {
    control.setCustomValidity(message);
    if (control.validity.valid) control.removeAttribute("aria-invalid");
  }

  function updateSkin() {
    skin.querySelector('input[name="skin_mode"]').required = true;
    const recordingIssues = skin.querySelector('input[name="skin_mode"]:checked')?.value === "issues";
    const hasSymptoms = skin.querySelector('input[type="checkbox"]:checked') !== null;
    setMessage(
      skin.querySelector('input[type="checkbox"]'),
      recordingIssues && !hasSymptoms
        ? "Select at least one symptom, or choose No issues." : ""
    );
    skin.querySelectorAll(".skin-area").forEach(area => {
      const severity = area.querySelector("select");
      severity.required = recordingIssues && area.querySelector('input[type="checkbox"]:checked') !== null;
      setMessage(
        severity,
        severity.required && !severity.value
          ? "Choose a severity for this area's selected symptoms." : ""
      );
    });
  }

  function updateRetinol() {
    retinol.querySelector('input[name="usage"]').required = true;
    const used = retinol.querySelector('input[name="usage"]:checked')?.value === "used";
    const hasLocation = retinol.querySelector('input[name="locations"]:checked') !== null;
    setMessage(
      retinol.querySelector('input[name="locations"]'),
      used && !hasLocation
        ? "Select at least one application location, or choose Not used tonight." : ""
    );
  }

  for (const [form, update] of [[skin, updateSkin], [retinol, updateRetinol]]) {
    form.addEventListener("change", () => {
      update();
      form.querySelectorAll('[aria-invalid="true"]').forEach(control => {
        if (control.validity.valid) control.removeAttribute("aria-invalid");
      });
    });
    form.addEventListener("invalid", event => {
      const area = event.target.closest("details");
      if (area) area.open = true;
      event.target.setAttribute("aria-invalid", "true");
    }, true);
    update();
  }
})();

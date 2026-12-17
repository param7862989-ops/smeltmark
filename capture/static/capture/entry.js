// Offer only the units that fit the chosen item. The unit is never picked for the person:
// kWh and MWh differ a thousandfold. Without this script the server still checks the pair.
const item = document.querySelector("select[name=item]");
const unit = document.querySelector("select[name=unit]");
const units = JSON.parse(document.getElementById("item-units").textContent);

function fitUnits() {
  const allowed = units[item.value];
  for (const option of unit.options) {
    option.hidden = option.disabled =
      Boolean(option.value && allowed && !allowed.includes(option.value));
  }
  if (allowed && !allowed.includes(unit.value)) unit.value = "";
}

item.addEventListener("change", fitUnits);
fitUnits();

// After a refused entry, go to the first problem; on a phone it is far down the page.
item.form.querySelector(".problem")?.scrollIntoView({ block: "center" });

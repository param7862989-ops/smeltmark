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

// Ask who made it only for materials that bring emissions with them, and offer only the
// suppliers of that material. Our own processes could have made any of them.
const makerBox = document.getElementById("maker");
const maker = document.querySelector("select[name=maker]");
const makers = JSON.parse(document.getElementById("makers").textContent);

function fitMakers() {
  makerBox.hidden = !makers.items.includes(item.value);
  for (const option of maker.options) {
    const makes = makers.goods[option.value];
    option.hidden = option.disabled = Boolean(makes && makes !== item.value);
  }
  if (maker.selectedOptions[0]?.disabled) maker.value = "";
}

// Only an alloy's carbon has to be asked for: the rest have official values.
const carbonBox = document.getElementById("carbon");
const alloys = JSON.parse(document.getElementById("alloys").textContent);

function fitCarbon() { carbonBox.hidden = !alloys.includes(item.value); }

function fit() { fitUnits(); fitMakers(); fitCarbon(); }
item.addEventListener("change", fit);
fit();

// After a refused entry, go to the first problem; on a phone it is far down the page.
item.form.querySelector(".problem")?.scrollIntoView({ block: "center" });

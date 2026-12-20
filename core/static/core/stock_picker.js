(() => {
    const rows = JSON.parse(document.getElementById("stock-choices").textContent);
    const field = name => document.getElementById("id_" + name);
    const exchange = field("receiving_bank");
    const bank = exchange || field("blood_bank");
    const group = field(exchange ? "required_blood_group" : "blood_group");
    const component = field(exchange ? "required_component" : "blood_component");
    const units = field("required_units");
    const options = Array.from(bank.options);
    const hint = document.createElement("small");
    hint.id = "bank-availability";
    hint.setAttribute("role", "status");
    bank.setAttribute("aria-describedby", hint.id);
    bank.after(hint);

    function update() {
        const count = units.valueAsNumber;
        const ready = group.value && component.value && Number.isInteger(count) && count > 0;
        const matches = new Map();
        for (const [id, g, c, available] of rows) {
            if (g === group.value && c === component.value && available >= count) {
                matches.set(String(id), available);
            }
        }
        const previous = bank.value;
        bank.replaceChildren(new Option("Choose a blood bank", ""));
        if (!ready) {
            hint.textContent = "Select the blood group, component and number of units to see available banks.";
            return;
        }
        for (const option of options) {
            if (matches.has(option.value)) {
                bank.add(new Option(option.text + " · " + matches.get(option.value) + " units available", option.value));
            }
        }
        if (matches.has(previous)) bank.value = previous;
        hint.textContent = matches.size
            ? "Stock can change. The bank must confirm availability before transfer or issuance."
            : "No bank has enough matching stock. Check nearby banks or refresh for updated stock.";
    }
    for (const input of [group, component, units]) input.addEventListener("input", update);
    update();
})();

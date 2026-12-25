export function focusDrawingField(message: string) {
  const invalid = document.querySelector<HTMLElement>('.door-form [data-door-field][data-check="error"]');
  if (invalid) {
    invalid.closest("details")?.setAttribute("open", "");
    invalid.scrollIntoView({ block: "center" });
    const control = invalid.matches("input, select, textarea") ? invalid : invalid.querySelector<HTMLElement>("input, select, textarea");
    control?.focus({ preventScroll: true });
    return;
  }
  const name = message.replace(/^请填写以下必填项：/, "").split(/、|格式|请输入|需小于/)[0]
    .replace(/^门框总/, "总").split("(")[0];
  const labels = document.querySelectorAll<HTMLElement>(".door-form label, .door-form div:has(> span:first-child)");
  for (const label of labels) {
    const text = label.textContent?.replace(/^[*\s]+/, "").split(/[（(]/)[0].trim();
    if (text !== name) continue;
    const field = label.parentElement?.querySelector<HTMLElement>("input, select, textarea");
    if (!field) continue;
    const details = field.closest("details");
    if (details) details.open = true;
    field.scrollIntoView({ block: "center" });
    field.focus({ preventScroll: true });
    return;
  }
}

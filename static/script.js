const reveal = document.getElementById("reveal");
if (reveal) reveal.onclick = () => {
  const box = document.getElementById("secret");
  box.hidden = !box.hidden;
  reveal.textContent = box.hidden ? "🎁 Open my gift box" : "Hide";
};
const copy = document.getElementById("copy");
if (copy) copy.onclick = async () => {
  const field = document.getElementById("invite");
  field.select();
  try { await navigator.clipboard.writeText(field.value); }
  catch { document.execCommand("copy"); }
  copy.textContent = "Copied!";
};
document.querySelectorAll("form[data-confirm]").forEach(f =>
  f.onsubmit = () => confirm(f.dataset.confirm));

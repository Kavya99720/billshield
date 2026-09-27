// Formats integer paise for display only -- this never computes, sums or edits an
// amount (POLICY §2, FR-35). No float division on money: the rupee/paise split uses
// integer Math.trunc/% to build an exact decimal string, which Intl.NumberFormat then
// only groups and labels.

const FORMATTER = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });

export function formatPaise(paise: number | null | undefined): string {
  if (paise === null || paise === undefined) return "—";
  const sign = paise < 0 ? "-" : "";
  const abs = Math.abs(paise);
  const rupees = Math.trunc(abs / 100);
  const subPaise = abs % 100;
  const decimal = `${sign}${rupees}.${String(subPaise).padStart(2, "0")}`;
  return FORMATTER.format(decimal as unknown as number);
}

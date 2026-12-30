export const spaced = (id: string) => id.replaceAll("_", " ");

export const roleName = (id: string) => {
  const text = spaced(id);
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** "impact_analyst" gives IA, "updater" gives Up. */
export function initials(id: string): string {
  const parts = id.split("_").filter(Boolean);
  const text = parts.length > 1 ? parts[0]![0]! + parts[1]![0]! : id.slice(0, 2);
  return parts.length > 1 ? text.toUpperCase() : text.charAt(0).toUpperCase() + text.slice(1);
}

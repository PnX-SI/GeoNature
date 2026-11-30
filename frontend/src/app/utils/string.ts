/**
 * Normalize a text for a comparison or a search: without accents (diacritics) and in lower case.
 *
 * @param value text to normalize (null and undefined give an empty string)
 * @returns the normalized text, e.g. "Éclosion" -> "eclosion"
 */
export function normalizeText(value: string | null | undefined): string {
  return (value ?? '').toString().normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
}

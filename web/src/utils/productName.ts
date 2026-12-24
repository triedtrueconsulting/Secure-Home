/**
 * Show this fork's name instead of Frigate's, whose name is a trademark.
 *
 * Doing it here keeps the translation files the same as upstream's, so new
 * releases merge without conflicts in every language.
 */
const PRODUCT_NAME = "Secure-Home";

// Frigate+ is a separate service by Frigate, Inc., so it keeps its name.
const FRIGATE = /Frigate(?!\s?\+|[\s-]?Plus)/g;

type Translations = { [key: string]: string | Translations };

function rename(value: string | Translations): string | Translations {
  if (typeof value === "string") {
    return value.replace(FRIGATE, PRODUCT_NAME);
  }

  return Object.fromEntries(
    Object.entries(value).map(([key, inner]) => [key, rename(inner)]),
  );
}

export function withProductName(translations: Translations): Translations {
  const renamed = rename(translations) as Translations;
  const menu = translations.menu;

  // this link opens Frigate's own documentation
  if (typeof menu === "object" && menu.documentation) {
    (renamed.menu as Translations).documentation = menu.documentation;
  }

  return renamed;
}

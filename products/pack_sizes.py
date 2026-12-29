"""Online wholesale pack settings; quantities and prices always remain per pair."""
BUNDLE_SIZES = tuple(range(3, 11))
PACK_SIZES = (0, *BUNDLE_SIZES)
PACK_CHOICES = [(0, "Not configured"), *((n, f"{n} pairs") for n in BUNDLE_SIZES)]

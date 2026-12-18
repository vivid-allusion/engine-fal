PROVIDER_NAME = "Fal.ai"
PROVIDER_HOMEPAGE = "https://fal.ai"
PLATFORM = "fal"
API_KEY_ENV_VAR = "FAL_KEY"
API_KEY_PATTERN = r"^[A-Za-z0-9-]{20,}(:[A-Za-z0-9-]{20,})?$"
# Where fal.ai can be reached and paid for: one worldwide service, no separate China service.
SERVICE_REGIONS = ("global",)
# Two-letter codes of countries fal.ai's terms say it does not serve; its terms name none (only "any U.S.-embargoed country").
REFUSED_COUNTRIES = ()

# ebay changelog

## 0.1.1

- Fix `call_ebay_api` failing for every REST API with `Failed to get operation=[…] from specTitle=[…]`. eBay's spec lookup service answers 404 for everything, so the image now patches eBay's server to fall back to eBay's documentation search (README, "Patches"). Still `@ebay/npm-public-api-mcp` 1.2.0 behind supergateway 4.4.0.

## 0.1.0

First release: `@ebay/npm-public-api-mcp` 1.2.0 behind supergateway 4.4.0, as Streamable HTTP at `/mcp`.

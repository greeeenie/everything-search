"""Fix Price catalog offers from literal Nuxt 2 state and public storefront HTML."""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from .base import Availability
from .dns import _count, _objects, _rating, _stock, _text
from .groceries import GroceryStorefront, catalog_price, clean_markup, first, priced_listing


_ASSIGNMENT = re.compile(r"\s*window\.__NUXT__\s*=\s*")
_SPACE = re.compile(r"\s*")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*", re.ASCII)
_NUMBER = re.compile(r"-?(?:(?:0|[1-9]\d*)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
_STRING_RUN = re.compile(r"""[^"'\\\x00-\x1f]+""")
_HEX_ESCAPE = {"u": re.compile(r"[a-fA-F0-9]{4}"), "x": re.compile(r"[a-fA-F0-9]{2}")}
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v",
            '"': '"', "'": "'", "\\": "\\", "/": "/"}
_LITERALS = {"true": True, "false": False, "null": None, "undefined": None}
_MAX_SCRIPT = 2_000_000
_MAX_VALUES = 200_000
_MAX_DEPTH = 64


@dataclass(frozen=True, slots=True)
class _Reference:
    name: str


class _NuxtLiterals:
    """Read the fixed IIFE wrapper and its literal values without interpreting JavaScript."""

    def __init__(self, source, start):
        self.source = source
        self.pos = start
        self.values_left = _MAX_VALUES

    def _peek(self):
        self.pos = _SPACE.match(self.source, self.pos).end()
        return self.source[self.pos:self.pos + 1]

    def _take(self, token):
        self._peek()
        if self.source.startswith(token, self.pos):
            self.pos += len(token)
            return True
        return False

    def _expect(self, token):
        if not self._take(token):
            raise ValueError("Unexpected Nuxt token")

    def _match(self, pattern):
        self._peek()
        if match := pattern.match(self.source, self.pos):
            self.pos = match.end()
            return match[0]
        raise ValueError("Invalid Nuxt literal")

    def _identifier(self):
        return self._match(_IDENTIFIER)

    def _string(self):
        quote = self._peek()
        self.pos += 1
        parts = []
        while self.pos < len(self.source):
            char = self.source[self.pos]
            if char == quote:
                self.pos += 1
                value = "".join(parts)
                if re.search(r"[\ud800-\udfff]", value):
                    return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
                return value
            if match := _STRING_RUN.match(self.source, self.pos):
                parts.append(match[0])
                self.pos = match.end()
                continue
            self.pos += 1
            if char == "\\":
                char = self.source[self.pos:self.pos + 1]
                self.pos += 1
                if pattern := _HEX_ESCAPE.get(char):
                    if not (match := pattern.match(self.source, self.pos)):
                        raise ValueError("Invalid Nuxt string escape")
                    parts.append(chr(int(match[0], 16)))
                    self.pos = match.end()
                elif char in _ESCAPES:
                    parts.append(_ESCAPES[char])
                elif char == "0" and not self.source[self.pos:self.pos + 1].isdigit():
                    parts.append("\0")
                else:
                    raise ValueError("Invalid Nuxt string escape")
            elif char in ("'", '"'):
                parts.append(char)
            else:
                raise ValueError("Invalid Nuxt string")
        raise ValueError("Unterminated Nuxt string")

    def _sequence(self, closing, read_item):
        items = []
        while not self._take(closing):
            items.append(read_item())
            if not self._take(","):
                self._expect(closing)
                break
        return items

    def _property(self, depth):
        char = self._peek()
        if char in ("'", '"'):
            key = self._string()
        elif char.isascii() and char.isdigit():
            key = self._match(_NUMBER)
        else:
            key = self._identifier()
        self._expect(":")
        return key, self._value(depth)

    def _value(self, depth):
        self._count_value()
        if depth > _MAX_DEPTH:
            raise ValueError("Nuxt state exceeds parser limits")
        char = self._peek()
        if char in ("'", '"'):
            return self._string()
        if self._take("{"):
            return dict(self._sequence("}", lambda: self._property(depth + 1)))
        if self._take("["):
            return self._sequence("]", lambda: self._value(depth + 1))
        if char in "-." or (char.isascii() and char.isdigit()):
            token = self._match(_NUMBER)
            if len(token) > 128:
                raise ValueError("Nuxt number exceeds parser limits")
            return float(token) if any(marker in token for marker in ".eE") else int(token)
        name = self._identifier()
        if name == "void":
            self._expect("0")
            return None
        if name in _LITERALS:
            return _LITERALS[name]
        return _Reference(name)

    def _count_value(self):
        self.values_left -= 1
        if self.values_left < 0:
            raise ValueError("Nuxt state exceeds parser limits")

    def _resolve(self, value, parameters, depth=0, seen=()):
        # Count referenced containers again to bound the expanded state as well as its source.
        self._count_value()
        if depth > _MAX_DEPTH:
            raise ValueError("Nuxt state exceeds parser limits")
        if isinstance(value, _Reference):
            if value.name not in parameters or value.name in seen:
                raise ValueError("Unknown Nuxt identifier")
            return self._resolve(parameters[value.name], {}, depth, (*seen, value.name))
        if isinstance(value, dict):
            return {key: self._resolve(item, parameters, depth + 1, seen) for key, item in value.items()}
        if isinstance(value, list):
            return [self._resolve(item, parameters, depth + 1, seen) for item in value]
        return value

    def _mutation_step(self):
        if self._take("."):
            return self._identifier()
        if self._take("["):
            char = self._peek()
            key = self._string() if char in ("'", '"') else int(self._match(_NUMBER))
            self._expect("]")
            return key
        return None

    def _apply_mutations(self, values, mutations):
        for root, steps, rhs in mutations:
            if root not in values:
                raise ValueError("Unknown Nuxt identifier")
            target = values[root]
            for step in steps[:-1]:
                if isinstance(target, dict) and isinstance(step, str):
                    target = target.get(step)
                elif isinstance(target, list) and isinstance(step, int) and 0 <= step < len(target):
                    target = target[step]
                else:
                    target = None
                    break
            if target is None:
                continue
            last = steps[-1]
            resolved = self._resolve(rhs, values)
            if isinstance(target, dict) and isinstance(last, str):
                target[last] = resolved
            elif isinstance(target, list) and isinstance(last, int) and 0 <= last < len(target):
                target[last] = resolved

    def parse(self):
        self._expect("(")
        if self._identifier() != "function":
            raise ValueError("Expected a Nuxt IIFE")
        self._expect("(")
        parameters = self._sequence(")", self._identifier)
        param_set = set(parameters)
        if len(param_set) != len(parameters):
            raise ValueError("Invalid Nuxt IIFE")
        self._expect("{")
        mutations = []
        while True:
            ident = self._identifier()
            if ident == "return":
                break
            if ident not in param_set:
                raise ValueError("Unknown Nuxt identifier")
            steps = []
            while (step := self._mutation_step()) is not None:
                steps.append(step)
            if not steps:
                raise ValueError("Expected a Nuxt return value")
            self._expect("=")
            rhs = self._value(0)
            self._take(";")
            mutations.append((ident, steps, rhs))
        state = self._value(0)
        self._take(";")
        self._expect("}")
        # Accept both (function(){...}()) and (function(){...})().
        grouped_function = self._take(")")
        self._expect("(")
        arguments = self._sequence(")", lambda: self._value(0))
        if not grouped_function:
            self._expect(")")
        self._take(";")
        if self._peek() or len(parameters) != len(arguments):
            raise ValueError("Invalid Nuxt IIFE")
        self.values_left = _MAX_VALUES
        values = {name: self._resolve(arg, {}) for name, arg in zip(parameters, arguments)}
        self._apply_mutations(values, mutations)
        return self._resolve(state, values)


def _parse_nuxt_state(script):
    if len(script) <= _MAX_SCRIPT and (match := _ASSIGNMENT.match(script)):
        try:
            return _NuxtLiterals(script, match.end()).parse()
        except ValueError:
            return None
    return None


def _listing_availability(item, price) -> Availability:
    stock_fields = ("inStock", "isAvailable", "stocks")
    if item.get("active") is False or any(item.get(key) == 0 for key in stock_fields):
        return "out_of_stock"
    availability = [_stock(item.get(key)) for key in (*stock_fields, "availability")]
    if "out_of_stock" in availability:
        return "out_of_stock"
    if "preorder" in availability:
        return "preorder"
    if "in_stock" in availability or item.get("active") is True or item.get("availabilityType") == "primary":
        return "in_stock"
    return "in_stock" if price is not None else "unknown"


def _sku_from_url(url):
    if match := re.match(r"p-(\d+)", urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]):
        return match[1]
    return None


class FixPriceConnector(GroceryStorefront):
    name, domain = "fix_price", "fix-price.com"
    origin = "https://fix-price.com"
    product_path = r"/catalog/(?:[^/]+/)*p-\d+[^/]*/?"
    search_path = "/search"
    search_parameter = "q"
    fast_http = True
    link_selector = 'a.product-link[href*="/p-"], a[href*="/p-"]'
    tile_selector = 'article, .product-card, [class*="product-card__wrapper"]'
    search_options = {"wait_selector": link_selector, "wait_for_challenge": False}
    card_options = {**search_options, "wait_selector": "h1"}

    def _product_url(self, value):
        if isinstance(value, str) and value and not value.startswith(("/", "http:", "https:")):
            value = "/catalog/" + value.removeprefix("catalog/")
        return super()._product_url(value)

    def _use_http_search(self, rows, result):
        return super()._use_http_search(rows, result) or (
            bool(rows) and all(row.availability == "out_of_stock" for row in rows)
        )

    def _product_listing(self, item, card_url):
        sku = _text(first(item, "sku", "id"))
        raw_url = _text(item.get("url"))
        url = self._product_url(raw_url)
        if card_url:
            if (sku or (url and _sku_from_url(url))) != _sku_from_url(card_url):
                return None
            url = card_url
        if not url:
            return None
        feedback = item.get("feedback")
        images = [item.get("image")]
        if isinstance(item.get("images"), list):
            images.extend(item["images"])
        images = [image.get("src") or image if isinstance(image, dict) else image for image in images]
        listing = priced_listing(
            {**item, "url": url, "image": images}, origin=self.origin, path="/catalog/",
        )
        if listing is None:
            return None
        listing.sku = sku or _sku_from_url(url)
        listing.availability = _listing_availability(item, listing.price)
        special = item.get("specialPrice")
        if isinstance(special, dict) and (conditional := catalog_price(special.get("price"))) is not None:
            if listing.price is not None and conditional < listing.price:
                listing.conditional_price = conditional
                listing.price_conditions = ["fix_price_card"]
        if isinstance(feedback, dict):
            listing.rating = _rating(feedback.get("rating"))
            reviews = feedback.get("reviews")
            if isinstance(reviews, dict):
                listing.reviews_count = _count(first(reviews, "count", "display"))
        extra = item.get("extraDescriptions")
        for field in extra if isinstance(extra, list) else ():
            if isinstance(field, dict) and (name := _text(field.get("alias"))) and (
                value := clean_markup(field.get("value"))
            ):
                listing.specifications.setdefault(name, value)
        return listing

    def _structured(self, soup, capture, card_url):
        for script in soup.find_all("script", string=_ASSIGNMENT):
            state = _parse_nuxt_state(script.string)
            for node in _objects(state):
                items = [node.get("product")] if card_url else node.get("products")
                for item in items if isinstance(items, list) else ():
                    if isinstance(item, dict) and (listing := self._product_listing(item, card_url)):
                        yield listing
        yield from super()._structured(soup, capture, card_url)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        listing.sku = _sku_from_url(listing.url)

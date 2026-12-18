"""Product search over the Spanish ESCI catalog, step by step.

1. Normalize the titles: lowercase, lemmatize with spaCy, remove accents and stopwords.
2. Train Word2Vec with the normalized titles to get similar words (paradigmatic relations).
3. Index the normalized titles with BM25.
4. For a query: normalize it like the titles, add similar words (query expansion) and add up the
   BM25 scores of its words in each title.
"""

import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import bm25s
import numpy as np
import pandas as pd
import spacy
from gensim.models import Word2Vec
from nltk.corpus import stopwords

ROOT = Path(__file__).parent
PRODUCTS_PATH = ROOT / "dataset" / "shopping_queries_dataset_products.parquet"
EXAMPLES_PATH = ROOT / "dataset" / "shopping_queries_dataset_examples.parquet"
CACHE = ROOT / "cache"


# Data

def load_products():
    """Spanish products: id, title and brand."""
    return pd.read_parquet(
        PRODUCTS_PATH,
        columns=["product_id", "product_title", "product_brand"],
        filters=[("product_locale", "==", "es")],
    ).reset_index(drop=True)


def load_queries():
    """Unique queries of the Spanish subset."""
    queries = pd.read_parquet(EXAMPLES_PATH, columns=["query"], filters=[("product_locale", "==", "es")])
    return queries["query"].drop_duplicates().tolist()


# Step 1: normalization

def remove_accents(text):
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


STOPWORDS = {remove_accents(word) for word in stopwords.words("spanish") + stopwords.words("english")}


def has_digits(word):
    return any(char.isdigit() for char in word)


def is_content_word(word):
    return len(word) > 1 and word not in STOPWORDS


def forms_and_lemmas(doc):
    """(form, lemma) of each word of a spaCy doc, without accents.

    Words keep their lemma. Tokens with digits (models, sizes: "iphone11", "500ml") are kept as
    written. Punctuation and symbols are dropped.
    """
    pairs = []
    for token in doc:
        form = remove_accents(token.text)
        if token.is_alpha:
            # Verbs with an attached pronoun ("encargarse") get the lemma "encargar el": keep the verb
            lemma = remove_accents(token.lemma_).split()
            pairs.append((form, lemma[0] if lemma else form))
        elif re.fullmatch(r"[a-z0-9]+", form) and has_digits(form):
            pairs.append((form, form))
    return pairs


def normalize_titles(nlp, titles):
    """Normalized titles (lists of lemmas) and the lemma of each form.

    spaCy can give the same word different lemmas in different titles ("adidas" -> "adidas" or
    "adida"). Each form keeps the lemma spaCy gave it most often, so that a word is always
    normalized the same way, in the titles and in the queries.
    """
    titles_path = CACHE / "normalized_titles.txt"
    lemmas_path = CACHE / "lemma_of.json"
    if titles_path.exists() and lemmas_path.exists():
        normalized_titles = [line.split() for line in titles_path.read_text(encoding="utf-8").split("\n")]
        lemma_of = json.loads(lemmas_path.read_text(encoding="utf-8"))
        return normalized_titles, lemma_of

    # 1.1 Forms of each title, and how many times each form got each lemma.
    # Lowercase first: in Title Case spaCy takes the words as proper nouns and doesn't lemmatize them.
    title_forms = []
    lemma_votes = defaultdict(Counter)  # form -> {lemma: times}
    for doc in nlp.pipe((title.lower() for title in titles), batch_size=500):
        pairs = forms_and_lemmas(doc)
        title_forms.append([form for form, lemma in pairs])
        for form, lemma in pairs:
            lemma_votes[form][lemma] += 1

    # 1.2 The most frequent lemma of each form
    lemma_of = {}
    for form, votes in lemma_votes.items():
        lemma_of[form] = votes.most_common(1)[0][0]

    # 1.3 Titles as lemmas, without stopwords
    normalized_titles = []
    for forms in title_forms:
        lemmas = [lemma_of[form] for form in forms]
        normalized_titles.append([lemma for lemma in lemmas if is_content_word(lemma)])

    CACHE.mkdir(exist_ok=True)
    titles_path.write_text("\n".join(" ".join(title) for title in normalized_titles), encoding="utf-8")
    lemmas_path.write_text(json.dumps(lemma_of, ensure_ascii=False), encoding="utf-8")
    return normalized_titles, lemma_of


# Step 2: similar words (paradigmatic relations)

def train_word2vec(normalized_titles):
    """Word2Vec with each normalized title as a sentence.

    - vector_size=100: numbers per word
    - window=5: words to each side used as context
    - min_count=5: words that appear fewer times get no vector
    - sg=1: skip-gram, which works better than CBOW with rare words
    """
    model_path = CACHE / "word2vec.model"
    if model_path.exists():
        return Word2Vec.load(str(model_path))
    word2vec = Word2Vec(
        sentences=normalized_titles,
        vector_size=100,
        window=5,
        min_count=5,
        sg=1,
        epochs=10,
        workers=4,
        seed=42,
    )
    CACHE.mkdir(exist_ok=True)
    word2vec.save(str(model_path))
    return word2vec


# Step 2.1: filters for the similar words.
# Word2Vec puts together words that appear in the same place of the titles. Some of them are not
# synonyms: other values of the same attribute (mujer -> hombre, negro -> blanco) and brands
# (movil -> oukitel).

ATTRIBUTE_VALUES = {
    "gender": [
        {"mujer", "senora", "dama", "femenino", "chica", "nina", "women", "woman", "womens", "girl"},
        {"hombre", "caballero", "masculino", "chico", "nino", "men", "man", "mens", "boy"},
    ],
    "age": [
        {"mujer", "hombre", "senora", "caballero", "dama", "adulto", "women", "woman", "men", "man"},
        {"nino", "nina", "infantil", "bebe", "junior", "kid", "kids", "baby", "girl", "boy"},
    ],
    "color": [
        {"negro", "black"}, {"blanco", "white"}, {"gris", "grey", "gray"}, {"rojo", "red"},
        {"azul", "blue"}, {"verde", "green"}, {"amarillo", "yellow"}, {"naranja", "orange"},
        {"rosa", "pink"}, {"morado", "purpura", "violeta", "lila", "purple"}, {"marron", "brown"},
        {"beige"}, {"plateado", "plata", "silver"}, {"dorado", "oro", "gold"}, {"transparente"},
    ],
    "size": [
        {"pequeno", "mini", "small"}, {"mediano", "medium"}, {"grande", "large"}, {"extragrande"},
        {"xs"}, {"xl"}, {"xxl"}, {"xxxl"},
    ],
    "side": [{"izquierdo", "left"}, {"derecho", "right"}],
    "position": [{"delantero", "front"}, {"trasero", "rear"}],
}


def attribute_values(word):
    """The value of each attribute of a word of the lists: "mujer" -> {"gender": 0, "age": 0}."""
    values = {}
    for attribute, value_list in ATTRIBUTE_VALUES.items():
        for value, words in enumerate(value_list):
            if word in words:
                values[attribute] = value
    return values


def conflicts(candidate, query_words):
    """True if `candidate` is another value of an attribute of a query word ("hombre" for "mujer")."""
    candidate_values = attribute_values(candidate)
    for word in query_words:
        for attribute, value in attribute_values(word).items():
            if attribute in candidate_values and candidate_values[attribute] != value:
                return True
    return False


def same_value_words(word):
    """Words of the lists with the same values as `word`: "mujer" -> "dama", "senora", ..."""
    words = set()
    for value_list in ATTRIBUTE_VALUES.values():
        for value_words in value_list:
            if word in value_words:
                words |= value_words
    return [other for other in sorted(words) if other != word and not conflicts(other, [word])]


def find_brand_words(brands, word_count, min_ratio=0.03):
    """Words used mostly as a brand.

    A word is a brand when the products with that brand are at least `min_ratio` of the times the
    word appears in the titles: "oukitel" (33 products, 33 times) is a brand, "casa" (4 products,
    3364 times) is not.
    """
    brand_products = Counter(remove_accents(brand).strip() for brand in brands.dropna())
    brand_words = set()
    for word, products in brand_products.items():
        if word in word_count and products / word_count[word] >= min_ratio:
            brand_words.add(word)
    return brand_words


# Step 3: BM25

def build_bm25(normalized_titles):
    """BM25 index of the normalized titles: the score of each word in each title (k1=1.2, b=0.75)."""
    retriever = bm25s.BM25(k1=1.2, b=0.75)
    retriever.index(normalized_titles, show_progress=False)
    return retriever


# Step 4: search

class SearchEngine:
    def __init__(self, products=None):
        self.products = load_products() if products is None else products
        self.nlp = spacy.load("es_core_news_md", disable=["parser", "ner"])

        self.normalized_titles, self.lemma_of = normalize_titles(self.nlp, self.products["product_title"].fillna(""))
        self.word_count = Counter(word for title in self.normalized_titles for word in title)
        self.word2vec = train_word2vec(self.normalized_titles)
        self.brand_words = find_brand_words(self.products["product_brand"], self.word_count)
        self.retriever = build_bm25(self.normalized_titles)

    def normalize_query(self, query):
        """Words of the query, normalized like the titles."""
        words = []
        for form, lemma in forms_and_lemmas(self.nlp(query.lower())):
            word = self.lemma_of.get(form, lemma)  # the same lemma as in the titles
            if is_content_word(word) and word not in words:
                words.append(word)
        return words

    def similar_words(self, word, query_words, min_similarity=0.6, filters=True):
        """Words similar to `word` that can be added to the query, from most to least similar.

        Words with digits are neither expanded nor added: a model or a size must match exactly.
        With `filters`, brands and other values of the query's attributes are not added, and the
        words of the attribute lists are expanded only with the words that have the same value.
        """
        wv = self.word2vec.wv
        if word not in wv or has_digits(word):
            return []

        if filters and attribute_values(word):
            similar = []
            for other in same_value_words(word):
                if other in wv and not conflicts(other, query_words):
                    similar.append((other, float(wv.similarity(word, other))))
            similar.sort(key=lambda pair: pair[1], reverse=True)
            # They mean the same, so they pass even if Word2Vec doesn't find them similar enough
            return [(other, max(similarity, min_similarity)) for other, similarity in similar]

        similar = []
        for other, similarity in wv.most_similar(word, topn=30):
            if has_digits(other):
                continue
            if filters and (other in self.brand_words or conflicts(other, query_words)):
                continue
            similar.append((other, similarity))
        return similar

    def expand(self, words, num_similar=3, min_similarity=0.6, expansion_weight=0.5, filters=True):
        """Query words with weight 1, plus up to `num_similar` similar words of each one with
        weight `expansion_weight` * similarity."""
        terms = {word: 1.0 for word in words}
        for word in words:
            for other, similarity in self.similar_words(word, words, min_similarity, filters)[:num_similar]:
                if similarity >= min_similarity and other not in terms:
                    terms[other] = expansion_weight * similarity
        return terms

    def search(self, query, k=10, expansion=True):
        """The searched words with their weights, and the `k` products with the highest score."""
        words = self.normalize_query(query)
        terms = self.expand(words) if expansion else {word: 1.0 for word in words}
        terms = {word: weight for word, weight in terms.items() if word in self.retriever.vocab_dict}  # words in no title don't count

        # Score of each title: the BM25 score of each searched word, times the weight of the word
        scores = np.zeros(len(self.products))
        for word, weight in terms.items():
            scores += weight * self.retriever.get_scores([word])

        # The catalog has products with the same title: look further and show each title once
        top = np.argsort(-scores)[: 5 * k]
        top = top[scores[top] > 0]
        results = self.products.loc[top, ["product_id", "product_title", "product_brand"]].assign(score=scores[top], row=top)
        results = results.drop_duplicates("product_title").head(k).reset_index(drop=True)
        return terms, results

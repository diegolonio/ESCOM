"""Next-word suggestions for the search bar (syntagmatic relations), step by step.

1. Split the titles and the real queries into phrases, and the phrases into words. Words are kept
   as written (lowercase, with stopwords), since the suggestions are shown in the search bar.
2. Count words, bigrams and trigrams. Queries count 5 times: they show how people write in a
   search bar.
3. Candidates for the next word: the words that follow the last two typed words (trigrams), or the
   last one (bigrams) when the trigrams don't have them (stupid backoff).
4. Rerank the candidates with the PMI between each one and the rest of the query, counted in the
   titles, so that the whole query matters and not only the last words.
5. When the last word is not finished, the candidates are the words that start with what was typed.
"""

import math
import pickle
import re
from collections import Counter, defaultdict

import numpy as np

from search_engine import CACHE, STOPWORDS, conflicts, remove_accents

WORD = re.compile(r"[0-9a-záéíóúüñç]+")
LAST_WORD = re.compile(r"[0-9a-záéíóúüñç]+$")
# Titles pack several phrases separated by commas, brackets or dashes: n-grams don't cross them
PHRASE_SEPARATOR = re.compile(r"[,;:|()\[\]{}/+]| - | – ")

CACHE_PATH = CACHE / "suggestions.pkl"


# Step 1: phrases and words

def phrases(text):
    """Phrases of a title or query, as lists of words."""
    for phrase in PHRASE_SEPARATOR.split(text.lower()):
        words = WORD.findall(phrase)
        if words:
            yield words


# Step 2: counts

def count_ngrams(titles, queries, query_weight, min_count):
    """Counts of words, bigrams and trigrams of the titles and the queries.

    Words are counted without accents ("jardin" and "jardín" are the same word); `written_as` keeps
    the most frequent way of writing each one, which is the one shown in the suggestions.
    Bigrams and trigrams that appear fewer than `min_count` times are dropped.
    """
    texts = [(title, 1) for title in titles] + [(query, query_weight) for query in queries]

    # 2.1 Words and bigrams
    word_count = Counter()
    written_forms = defaultdict(Counter)
    bigram_count = Counter()
    for text, weight in texts:
        for phrase in phrases(text):
            words = [remove_accents(word) for word in phrase]
            for written, word in zip(phrase, words):
                word_count[word] += weight
                written_forms[word][written] += 1
            for bigram in zip(words, words[1:]):
                bigram_count[bigram] += weight

    written_as = {word: forms.most_common(1)[0][0] for word, forms in written_forms.items()}
    bigram_count = Counter({bigram: count for bigram, count in bigram_count.items() if count >= min_count})

    # 2.2 Trigrams. A trigram can't appear min_count times if its two bigrams don't, so only those are counted.
    trigram_count = Counter()
    for text, weight in texts:
        for phrase in phrases(text):
            words = [remove_accents(word) for word in phrase]
            for trigram in zip(words, words[1:], words[2:]):
                if trigram[:2] in bigram_count and trigram[1:] in bigram_count:
                    trigram_count[trigram] += weight
    trigram_count = Counter({trigram: count for trigram, count in trigram_count.items() if count >= min_count})

    return word_count, written_as, bigram_count, trigram_count


def titles_with_each_word(titles):
    """For each word, the numbers of the titles that contain it (for the PMI)."""
    titles_with = defaultdict(list)
    for number, title in enumerate(titles):
        words = {remove_accents(word) for phrase in phrases(title) for word in phrase}
        for word in words:
            titles_with[word].append(number)
    return {word: np.array(numbers) for word, numbers in titles_with.items()}


class Suggester:
    def __init__(self, titles, queries, query_weight=5, min_count=3, backoff=0.4, pmi_weight=0.5):
        self.min_count = min_count
        self.backoff = backoff
        self.pmi_weight = pmi_weight

        if CACHE_PATH.exists():
            with open(CACHE_PATH, "rb") as file:
                counts = pickle.load(file)
        else:
            word_count, written_as, bigram_count, trigram_count = count_ngrams(titles, queries, query_weight, min_count)
            counts = {
                "word_count": word_count,
                "written_as": written_as,
                "bigram_count": bigram_count,
                "trigram_count": trigram_count,
                "titles_with": titles_with_each_word(titles),
                "num_titles": len(titles),
            }
            CACHE.mkdir(exist_ok=True)
            with open(CACHE_PATH, "wb") as file:
                pickle.dump(counts, file)

        self.word_count = counts["word_count"]
        self.written_as = counts["written_as"]
        self.titles_with = counts["titles_with"]
        self.num_titles = counts["num_titles"]
        self.total_words = sum(self.word_count.values())

        # The words that follow each word and each pair of words, to look them up quickly:
        # following["silla"]["de"] = times "silla de" appears
        # following_pair[("silla", "de")]["oficina"] = times "silla de oficina" appears
        self.following = defaultdict(dict)
        for (first, second), count in counts["bigram_count"].items():
            self.following[first][second] = count
        self.following_pair = defaultdict(dict)
        for (first, second, third), count in counts["trigram_count"].items():
            self.following_pair[(first, second)][third] = count

        # Words that can complete a word being typed, from most to least frequent
        self.frequent_words = sorted(
            (word for word, count in self.word_count.items() if count >= min_count),
            key=self.word_count.get,
            reverse=True,
        )

    # Step 3: next-word probabilities (stupid backoff)

    def next_word_probabilities(self, typed):
        """Probability of each word to come after the typed words.

        P(w | last two words) from the trigrams when there is one, or else
        backoff * P(w | last word) from the bigrams.
        """
        last = typed[-1]
        probabilities = {}
        for word, count in self.following.get(last, {}).items():
            probabilities[word] = self.backoff * count / self.word_count[last]

        if len(typed) >= 2:
            pair = (typed[-2], last)
            for word, count in self.following_pair.get(pair, {}).items():
                probabilities[word] = count / self.following[pair[0]][pair[1]]
        return probabilities

    # Step 4: the rest of the query (PMI)

    def pmi(self, context, candidates):
        """For each candidate, the sum of its PMI with each context word.

        PMI: log of how many more times two words are in the same title than if they were
        independent (positive: they go together; negative: they rarely do), clipped to [-3, 3].
        """
        pmi = {candidate: 0.0 for candidate in candidates}
        for word in context:
            word_titles = self.titles_with.get(word)
            if word_titles is None:
                continue
            # Mark the titles with the context word, then count the marked titles of each candidate
            has_word = np.zeros(self.num_titles, dtype=bool)
            has_word[word_titles] = True
            for candidate in candidates:
                candidate_titles = self.titles_with.get(candidate, [])
                together = has_word[candidate_titles].sum()
                expected = len(word_titles) * len(candidate_titles) / self.num_titles
                pmi[candidate] += min(3.0, max(-3.0, math.log((together + 0.5) / (expected + 0.5))))
        return pmi

    def rank(self, typed, candidates, k):
        """The `k` best candidates: log(probability) + pmi_weight * PMI with the rest of the query."""
        # No repeated words, and no other value of an attribute of the query (mujer -> hombre)
        candidates = {
            word: probability for word, probability in candidates.items()
            if word not in typed and not conflicts(word, typed)
        }
        if not candidates:
            return []

        # Context for the PMI: the typed content words except the last one, which the n-grams already use
        context = [word for word in typed[:-1] if word not in STOPWORDS]
        best = sorted(candidates, key=candidates.get, reverse=True)[: 4 * k]
        pmi = self.pmi(context, best)
        score = {word: math.log(candidates[word]) + self.pmi_weight * pmi[word] for word in best}
        return sorted(best, key=score.get, reverse=True)[:k]

    # Step 5: completing the word being typed

    def completions(self, prefix, k):
        """The `k` most frequent words that start with `prefix`, with their relative frequency."""
        found = {}
        for word in self.frequent_words:
            if word.startswith(prefix):
                found[word] = self.word_count[word] / self.total_words
                if len(found) == k:
                    break
        return found

    def suggest(self, text, k=8):
        """Suggestions for the text of the search bar.

        Returns dicts with the full suggested query and `typed`, the number of leading characters
        that the user already typed (the rest is what the suggestion adds).
        """
        # The words already written and the word being typed (empty after a space)
        lowered = text.lower()
        match = LAST_WORD.search(lowered)
        prefix = match.group() if match else ""
        before = text[: match.start()] if match else text
        typed = [remove_accents(word) for word in WORD.findall(lowered[: len(before)])]
        prefix_word = remove_accents(prefix)

        # Words that complete the one being typed: first among the ones that can follow the
        # previous words, and if there are none, among all the words
        completing = {}
        if typed:
            following = self.next_word_probabilities(typed)
            completing = {word: p for word, p in following.items() if word.startswith(prefix_word)}
        if not completing and prefix_word:
            completing = self.completions(prefix_word, 3 * k)
        completing = self.rank(typed, completing, k)

        if self.word_count.get(prefix_word, 0) < 50:
            return [self.completion(before, prefix, word) for word in completing]

        # The word being typed is already a frequent word: also suggest the word that goes after it.
        # If a longer word is more frequent ("fun" -> "funda"), the completions go first.
        with_prefix = typed + [prefix_word]
        after = self.rank(with_prefix, self.next_word_probabilities(with_prefix), k)
        completed = before + prefix
        after = [{"text": f"{completed} {self.written_as[word]}", "typed": len(completed)} for word in after]
        longer = [word for word in completing if word != prefix_word]

        most_frequent_longer = max((self.word_count[word] for word in longer), default=0)
        longer = [self.completion(before, prefix, word) for word in longer]
        if most_frequent_longer > self.word_count[prefix_word]:
            return (longer[: k - 3] + after)[:k]
        return (after[: k - 2] + longer)[:k]

    def completion(self, before, prefix, word):
        """Suggestion that completes `prefix` with `word`, as it is usually written."""
        written = self.written_as[word]
        same = 0  # characters of the prefix that are already in the word (it may differ in accents)
        while same < min(len(prefix), len(written)) and remove_accents(prefix[same]) == remove_accents(written[same]):
            same += 1
        start = before if before == "" or before.endswith(" ") else before + " "
        return {"text": start + written, "typed": len(start) + same}

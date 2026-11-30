/** Everything the landing page says. Reports and numbers are real (eval/fixtures/real_reports and measured runs). */

const unsplash = (id: string, w = 1600) => `https://images.unsplash.com/photo-${id}?auto=format&fit=crop&w=${w}&q=72`;

// Every photo below was checked to load and to fit the brief (warm, quiet, about reading and writing).
export const PHOTOS = {
  pages: unsplash("1457369804613-52c61a468e7d"), // scattered open pages
  coffeeBook: unsplash("1544716278-ca5e3f4abd8c"), // an open book and coffee on white
  pen: unsplash("1455390582262-044cdead277a"), // a fountain pen writing
  stack: unsplash("1516979187457-637abb4f9353"), // a quiet stack of books
  corridor: unsplash("1481627834876-b7833e8f5570"), // a library corridor under warm bulbs
  night: unsplash("1532012197267-da84d127e765"), // a dark library, one book in the air
  curved: unsplash("1524995997946-a1c2e315a42f"), // curved shelves
  shelves: unsplash("1507842217343-583bb7270b66"), // full shelves
  wall: unsplash("1521587760476-6c12a4b040da"), // a wall of spines
  bound: unsplash("1491841573634-28140fc7ced7"), // old bound volumes
  shop: unsplash("1526243741027-444d633d7365"), // bookshop shelves
  held: unsplash("1519682337058-a94d519337bc"), // a hand holding books
};

/** The scroll-world: one research run, told as six chapters from afternoon to night. */
export const CHAPTERS = [
  {
    n: "01",
    title: "You ask.",
    body: "One line is enough: a market, a policy, a scientific question. If it is too broad, it says so and offers narrower ones.",
    photo: PHOTOS.coffeeBook,
  },
  {
    n: "02",
    title: "It plans. You approve.",
    body: "An outline of five sections, each with a goal. Rename, add or remove sections before anything is written.",
    photo: PHOTOS.stack,
  },
  {
    n: "03",
    title: "It reads the web.",
    body: "While you are still reading the outline, it is already searching: the best pages for every section, from trusted sites first.",
    photo: PHOTOS.pages,
  },
  {
    n: "04",
    title: "It writes, citing every claim.",
    body: "No citation, no claim. Each sentence is tied to the page it came from, and numbers are copied exactly as written.",
    photo: PHOTOS.pen,
  },
  {
    n: "05",
    title: "It checks itself.",
    body: "A second pass reads every claim against its source. What is not supported is fixed or removed before you see it.",
    photo: PHOTOS.corridor,
  },
  {
    n: "06",
    title: "You question the report.",
    body: "Ask anything: a number, a comparison, where two sources disagree. Answers come only from the report, with their sources.",
    photo: PHOTOS.night,
  },
];

/** The six real reports the gallery shows (frozen for evaluation; the excerpts are quoted from them). */
export const REPORTS = [
  {
    kind: "Science and health",
    title: "Intermittent fasting and longevity: what the evidence says",
    excerpt:
      "Three fasting mimicking diet cycles were associated with a decrease of 2.5 years in median biological age, independent of weight loss.",
    words: 759,
    sources: 12,
    photo: PHOTOS.bound,
  },
  {
    kind: "Comparison",
    title: "Rust versus Go for backend services",
    excerpt: "New team members can contribute meaningful code within days, rather than months.",
    words: 662,
    sources: 12,
    photo: PHOTOS.shelves,
  },
  {
    kind: "Market and industry",
    title: "Quick commerce in India",
    excerpt:
      "The top five companies, Blinkit, Zepto, Swiggy Instamart, Flipkart Minutes and Amazon Now, account for approximately 96% of the market.",
    words: 690,
    sources: 12,
    photo: PHOTOS.shop,
  },
  {
    kind: "Market economics",
    title: "Vertical farming economics in Europe",
    excerpt: "Energy expenses constitute 25% to 35% of operating costs.",
    words: 561,
    sources: 4,
    photo: PHOTOS.curved,
  },
  {
    kind: "Market size",
    title: "Global healthcare AI market size in 2025",
    excerpt: "The market is expected to register a compound annual growth rate of 36.21% between 2026 to 2031.",
    words: 542,
    sources: 8,
    photo: PHOTOS.wall,
  },
  {
    kind: "Market size",
    title: "Generative AI in healthcare",
    excerpt: "Generative AI trends in 2026 indicate a shift toward multimodal models.",
    words: 464,
    sources: 8,
    photo: PHOTOS.held,
  },
];

/** Measured on real runs (Step 1 and Step 2 of the quality work, Nov 2026). */
export const NUMBERS = [
  { value: 55, suffix: " s", label: "from your approval to a finished, checked report (Gemini, measured)" },
  { value: 98, suffix: "%", label: "of claims confirmed against their sources, across five measured runs" },
  { value: 12, suffix: "", label: "sources read and cited in a typical report" },
  { value: 301, suffix: "", label: "test questions the report chat is scored on, from greetings to trick questions" },
];

/** A real exchange from the report chat ("Global Healthcare AI Market Size in 2025"). */
export const EXCHANGE = {
  question: "give me conflicts between different reports",
  answer: [
    "Mordor Intelligence projects the market will expand from USD 40.14 billion in 2025 to USD 251.36 billion by 2031.",
    "Grand View Research projects USD 26.6 billion in 2024, growing to USD 187.7 billion by 2030.",
    "The figures differ because they come from different sources and cover different periods and market definitions.",
  ],
};

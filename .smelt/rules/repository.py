from smelt.rules import forbid, modules

forbid(
    "project/no-examples",
    modules.containing_words("example", "examples"),
    hint="Show usage in docs and test the behavior under tests/.",
)

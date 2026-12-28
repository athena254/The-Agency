import pytest

from agency.work_statistics import descriptive_answer


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Calculate the mean of [1.2, -1, 0.4]", "0.2"),
        ("What is the median of the numbers [8, 1, 3, 2]? Reply with just the number.", "2.5"),
        (
            "For the numbers [4, 8], what is the population standard deviation, rounded to 3 decimal places?",
            "2.000",
        ),
        ("Sample standard deviation of [1, 3, 5]", "2"),
        ("Average of [12, 13], rounded to 0 decimal places", "12"),
        ("Median of [1000000000000000,1000000000000001]", "1000000000000000.5"),
        ("Sample standard deviation of [8]", None),
        ("Average of [1,2,]", None),
        ("Mean [1e999, 2]", None),
        ("Median [1,2] excluding outliers", None),
        ("Explain the mean of [1,2]", None),
        ("Mean of [1,2] and median of [1,2]", None),
        ("Average of [NaN,1]", None),
        ("Mean [" + "1," * 500 + "2]", None),
    ],
)
def test_descriptive_answer(message, expected):
    assert descriptive_answer(message) == expected

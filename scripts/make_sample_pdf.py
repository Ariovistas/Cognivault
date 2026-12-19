"""Regenerate sample_data/docs/machine-learning-basics.pdf (needs reportlab)."""

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

OUT = Path(__file__).resolve().parent.parent / "sample_data" / "docs" / "machine-learning-basics.pdf"

PAGES = [
    (
        "Machine Learning Basics",
        [
            "Supervised learning is a type of machine learning in which a model learns from labelled examples, "
            "where each input comes with the correct output. Classification predicts a category, such as spam or "
            "not spam, while regression predicts a number, such as a house price.",
            "Unsupervised learning finds structure in data that has no labels. Clustering groups similar items "
            "together, and k-means is a common clustering algorithm that assigns each point to the nearest of k centroids.",
        ],
    ),
    (
        "Overfitting and evaluation",
        [
            "Overfitting happens when a model learns the noise in its training data and performs well on that data "
            "but poorly on new data. Regularisation, more training data and early stopping all reduce overfitting.",
            "A validation set is data held back from training and used to tune settings. The test set is used once, "
            "at the end, to estimate how the model will perform on unseen data.",
            "Precision is the share of predicted positives that are truly positive, and recall is the share of real "
            "positives that the model finds.",
        ],
    ),
    (
        "Training with gradient descent",
        [
            "Gradient descent is an optimisation method that trains a model by repeatedly moving its parameters a "
            "small step in the direction that reduces the loss. The size of each step is set by the learning rate.",
            "If the learning rate is too large the loss can bounce around or diverge; if it is too small, training "
            "is very slow. Stochastic gradient descent estimates the gradient from a small random batch of examples "
            "instead of the whole training set, which makes each step much cheaper.",
            "A neural network is a model made of layers of simple units, where each unit computes a weighted sum of "
            "its inputs followed by a non-linear activation function such as ReLU. Backpropagation computes the "
            "gradient of the loss with respect to every weight by applying the chain rule layer by layer.",
        ],
    ),
]


def main() -> None:
    styles = getSampleStyleSheet()
    story = []
    for i, (title, paras) in enumerate(PAGES):
        story.append(Paragraph(title, styles["Heading1"]))
        for p in paras:
            story += [Paragraph(p, styles["BodyText"]), Spacer(1, 8)]
        if i < len(PAGES) - 1:
            story.append(PageBreak())
    SimpleDocTemplate(str(OUT), pagesize=A4, title="Machine Learning Basics").build(story)
    print("wrote", OUT)


if __name__ == "__main__":
    main()

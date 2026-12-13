"""LLM annotation of a traffic message, following the annotation guide.

Used twice: to pre-annotate the training set (an annotator then corrects every suggestion), and as
the "LLM" approach of the comparison. The instructions are sections 3, 4 and 6 of
`docs/annotation_guide.md`, read at run time, so the guide stays the single source of the rules.
The LLM never sees the test set during pre-annotation.
"""

from pathlib import Path

from pydantic_ai import Agent, ModelRetry
from pydantic_ai.models import Model

from metro_malin.config import PROJECT_ROOT
from metro_malin.nlp.schema import ANCHORS, Annotation

GUIDE = PROJECT_ROOT / "docs" / "annotation_guide.md"

TASK = """\
You annotate French public-transport traffic messages for an information-extraction dataset.
Apply the annotation guide below exactly. Output:
- `spans`: the segments of the MESSAGE BODY (never of the title), in reading order. `text` must be
  copied character for character from the message, without the surrounding words the guide
  excludes ("entre", "à", "vers", final punctuation). Give `effect` only on WHOLE_LINE, FROM and
  STATION segments: the effect of the impact they anchor.
- `cause`, `days`, `part_of_day` and `flags`: the message-level choices of the guide.
Annotate only what is written; when unsure, prefer leaving a segment out to inventing one.

The guide (in French):

{guide}
"""


def guide_rules(path: Path = GUIDE) -> str:
    """Sections 3 (categories), 4 (segments and rules) and 6 (hard cases) of the guide."""
    text = path.read_text(encoding="utf-8")
    categories = text[text.index("## 3. Catégories"):text.index("## 5. Déroulement")]
    hard_cases = text[text.index("## 6. Cas difficiles"):text.index("## 7. Constitution")]
    return categories + hard_cases


def build_annotator(model: Model | str | None, guide: str | None = None) -> Agent[None, Annotation]:
    agent = Agent(model, output_type=Annotation, instructions=TASK.format(guide=guide or guide_rules()),
                  retries=2, defer_model_check=True)

    @agent.output_validator
    def anchors_have_effects(annotation: Annotation) -> Annotation:
        """The guide's rule: every WHOLE_LINE, FROM and STATION segment carries its effect."""
        bare = [span.text for span in annotation.spans if span.label in ANCHORS and span.effect is None]
        if bare:
            raise ModelRetry(f"give the effect of the impact anchored on: {', '.join(bare)}")
        return annotation

    return agent


def message_prompt(title: str | None, message: str) -> str:
    return f"Titre (contexte, à ne pas annoter) : {title or '—'}\nMessage : {message}"


def annotate(agent: Agent[None, Annotation], title: str | None, message: str) -> Annotation:
    return agent.run_sync(message_prompt(title, message)).output

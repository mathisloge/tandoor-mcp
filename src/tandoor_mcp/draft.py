"""The recipe draft Claude hands to plan_recipe: plain steps with ingredients, or references to base recipes."""

from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, ValidationInfo, field_validator, model_validator

from tandoor_mcp.normalize import normalize, parse_amount, parse_factor

BASE_KEYWORD = "Grundrezept"


class _Model(BaseModel):
    # An unknown field is almost always a misspelled one; fail loudly so Claude corrects the draft.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IngredientIn(_Model):
    food: str = Field(min_length=1, description="Lebensmittel, z. B. „Zwiebel“; bei is_header der Überschrifttext")
    plural: str | None = Field(None, description="Pluralform des Lebensmittels; nur gebraucht, wenn es neu angelegt wird")
    amount: Decimal | None = Field(None, description="Menge, z. B. 250, „0,5“ oder „1/2“; leer = ohne Menge")
    unit: str | None = Field(None, description="Einheit, z. B. „g“, „EL“; leer = ohne Einheit")
    note: str = ""
    is_header: bool = False

    @field_validator("amount", mode="before")
    @classmethod
    def _amount(cls, v: Any, info: ValidationInfo) -> Decimal | None:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        try:
            return parse_amount(v)
        except ValueError as e:
            raise ValueError(f"Menge für „{info.data.get('food', '?')}“ ungültig: {e}") from None

    @field_validator("unit", mode="before")
    @classmethod
    def _unit(cls, v: Any) -> Any:
        return None if isinstance(v, str) and not v.strip() else v


class BaseRecipeRef(_Model):
    id: int | None = None
    name: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "BaseRecipeRef":
        if (self.id is None) == (self.name is None):
            raise ValueError("Grundrezept entweder per id oder per name angeben, genau eins von beiden")
        return self


class BaseRecipeStepIn(_Model):
    base_recipe: BaseRecipeRef
    factor: Decimal = Field(Decimal(1), description="Wie oft das Grundrezept gebraucht wird, z. B. 2 oder „0,5“")
    name: str | None = None

    @field_validator("factor", mode="before")
    @classmethod
    def _factor(cls, v: Any) -> Decimal:
        d = parse_factor(v) if isinstance(v, str) else parse_amount(v)
        if d <= 0:
            raise ValueError("Faktor muss größer als 0 sein")
        return d


class StepIn(_Model):
    name: str = ""
    instruction: str = ""
    time: int = Field(0, ge=0, description="Minuten")
    ingredients: list[IngredientIn] = []


def _step_kind(v: Any) -> str:
    if isinstance(v, dict):
        return "base" if "base_recipe" in v else "step"
    return "base" if isinstance(v, BaseRecipeStepIn) else "step"


Step = Annotated[
    Annotated[BaseRecipeStepIn, Tag("base")] | Annotated[StepIn, Tag("step")],
    Discriminator(_step_kind),
]


class Draft(_Model):
    name: str = Field(min_length=1)
    description: str = ""
    servings: int = Field(1, ge=1)
    servings_text: str = ""
    working_time: int = Field(0, ge=0, description="Minuten")
    waiting_time: int = Field(0, ge=0, description="Minuten")
    keywords: list[str] = []
    is_base_recipe: bool = Field(False, description="true vergibt das Schlagwort „Grundrezept“")
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def _flat_base_recipes(self) -> "Draft":
        # The keyword written by hand means the same as the flag; normalize it so the rule below always applies.
        if any(normalize(k) == normalize(BASE_KEYWORD) for k in self.keywords):
            self.keywords = [k for k in self.keywords if normalize(k) != normalize(BASE_KEYWORD)]
            self.is_base_recipe = True
        if self.is_base_recipe and any(isinstance(s, BaseRecipeStepIn) for s in self.steps):
            raise ValueError("Ein Grundrezept darf keine anderen Grundrezepte einbinden")
        return self

from pydantic import BaseModel, Field, field_validator, model_validator
from typing import List, Literal, Optional, Dict, Any


# ── Code mappings ──
LIE_CODES = {
    "T": "tee",
    "F": "fairway",
    "R": "rough",
    "B": "sand",      # bunker
    "G": "green",
}

CLUB_CODES = {
    "D": "Driver",
    "3W": "3-wood",
    "5W": "5-wood",
    "H": "Hybrid",
    "3": "3-iron",
    "4": "4-iron",
    "5": "5-iron",
    "6": "6-iron",
    "7": "7-iron",
    "8": "8-iron",
    "9": "9-iron",
    "G": "Gap wedge",
    "L": "Lob wedge",
    "P": "Putter",
}


class ShotModel(BaseModel):
    """
    Structured shot data from user input.

    The user provides 5 things per shot:
    { before_distance, lie_type, club_used, after_distance, after_lie }

    Lie codes: T = tee, F = fairway, R = rough, B = bunker, G = green
    Club codes: D, 3W, 5W, H, 3-9, G (gap), L (lob), P (putter)

    For putting (previous lie = G):
    - Input initial putt distance (feet)
    - Input how many putts to hole (as strokes_taken)
    """
    shot_id: str
    hole_number: int
    shot_number: int = Field(..., description="1 = tee shot, 2 = approach, etc.")

    # ── User input: { before_distance, lie_type, club_used, after_distance, after_lie } ──
    before_distance_yards: int = Field(
        ...,
        description="Yards to pin before this shot (feet if on green)"
    )
    before_lie: str = Field(
        ...,
        description="Lie code: T=tee, F=fairway, R=rough, B=bunker, G=green"
    )
    club: str = Field(
        ...,
        description="Club code: D, 3W, 5W, H, 3-9, G=gap, L=lob, P=putter"
    )
    after_distance_yards: Optional[int] = Field(
        None,
        description="Yards/feet to pin after this shot (NULL if not yet known)"
    )
    after_lie: Optional[str] = Field(
        None,
        description="Lie code after shot: T, F, R, B, G, or HOLE"
    )

    # ── Strokes ──
    strokes_taken: int = Field(
        default=1,
        description="Strokes used (1 for normal, 2+ for penalties, putt count for putting)"
    )

    # ── Auto-generated narrative for embedding ──
    narrative: Optional[str] = Field(
        None,
        description="Auto-generated from structured data. Leave null — backend generates this."
    )

    @field_validator("before_lie", "after_lie")
    @classmethod
    def validate_lie_code(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.upper()
        if v == "HOLE":
            return v
        if v not in LIE_CODES:
            raise ValueError(f"Invalid lie code: {v}. Must be one of: {', '.join(LIE_CODES.keys())}, HOLE")
        return v

    @field_validator("club")
    @classmethod
    def validate_club_code(cls, v: str) -> str:
        v = v.upper()
        if v not in CLUB_CODES:
            raise ValueError(f"Invalid club code: {v}. Must be one of: {', '.join(CLUB_CODES.keys())}")
        return v

    def before_lie_full(self) -> str:
        """Get full lie name for SG calculation."""
        return LIE_CODES.get(self.before_lie, self.before_lie.lower())

    def after_lie_full(self) -> Optional[str]:
        """Get full lie name for SG calculation."""
        if self.after_lie is None:
            return None
        if self.after_lie.upper() == "HOLE":
            return "hole"
        return LIE_CODES.get(self.after_lie, self.after_lie.lower())

    def club_full(self) -> str:
        """Get full club name for narrative."""
        return CLUB_CODES.get(self.club, self.club)


#: Representative distance in feet for each first-putt bucket. Used to turn a
#: tapped button into a number the strokes-gained model can work with.
FIRST_PUTT_FEET: dict[str, float] = {
    "tap_in": 2.0,   # inside 3 ft
    "short": 6.0,    # 3-10 ft
    "mid": 16.0,     # 10-25 ft
    "long": 35.0,    # 25 ft and out
}


class HoleResult(BaseModel):
    """Per-hole scorecard entry for simple round logging."""
    hole_number: int = Field(..., ge=1, le=18)
    par: int = Field(..., ge=3, le=5)
    yardage: Optional[int] = None
    score: int = Field(..., ge=1, le=15)
    putts: int = Field(default=2, ge=0, le=10)
    fairway: Optional[bool] = None  # True = hit, False = missed, None = par 3
    stroke_index: Optional[int] = Field(
        None, ge=1, le=18,
        description="Hole handicap (1 = hardest). Sets where handicap strokes fall "
                    "when capping at net double bogey; absent, they are spread evenly.",
    )
    gir: Optional[bool] = None      # Green in regulation
    first_putt: Optional[Literal["tap_in", "short", "mid", "long"]] = Field(
        None,
        description=(
            "How long the first putt was. Putt count alone is ambiguous — two "
            "putts from 40 feet is good play, two from 4 feet is not — so "
            "without this, putting and approach quality cannot be separated."
        ),
    )
    penalty_strokes: int = Field(
        default=0,
        ge=0,
        le=9,
        description="Penalty strokes on this hole (water, OB, lost ball). Already included in `score`.",
    )

    @property
    def first_putt_ft(self) -> Optional[float]:
        """Representative first-putt distance in feet, or None if not recorded."""
        return FIRST_PUTT_FEET.get(self.first_putt) if self.first_putt else None


class TeeBox(BaseModel):
    """Selected tee box for the round."""
    tee_name: str
    rating: Optional[float] = None
    slope: Optional[int] = None


class ManualCourse(BaseModel):
    """User-entered course data for rounds not in GolfCourseAPI.com."""
    holes: int = Field(..., ge=9, le=18, description="9 or 18 holes")
    par_values: List[int] = Field(..., description="Per-hole par values, count must equal holes")
    rating: Optional[float] = Field(None, ge=40, le=90, description="18-hole course rating, for the score differential")
    slope: Optional[int] = Field(None, ge=55, le=155, description="18-hole slope rating, for the score differential")
    
    @field_validator("par_values")
    @classmethod
    def validate_par_values(cls, v: List[int], info) -> List[int]:
        holes = info.data.get("holes")
        if holes is not None and len(v) != holes:
            raise ValueError(f"par_values count ({len(v)}) must equal holes ({holes})")
        for i, par in enumerate(v):
            if par not in (3, 4, 5):
                raise ValueError(f"par_values[{i}] = {par} must be 3, 4, or 5")
        return v
    
    @property
    def total_par(self) -> int:
        return sum(self.par_values)


class RoundPayload(BaseModel):
    user_id: str
    round_date: str
    course: Dict[str, Any]
    handicap_index: float = Field(
        ...,
        description="Player's Handicap Index at time of round (e.g. 15.2, 8.4)"
    )
    # --- NEW: Simple scorecard mode (optional, alternative to full shot data) ---
    course_id: Optional[str] = Field(
        None,
        description="Cached course ID from /courses/search"
    )
    tee_box: Optional[TeeBox] = None
    hole_data: Optional[List[HoleResult]] = None
    total_score: Optional[int] = None
    total_putts: Optional[int] = None
    # --- Manual course entry (alternative to API course) ---
    manual_course: Optional[ManualCourse] = Field(
        None,
        description="User-entered course data. Mutually exclusive with course_id/tee_box."
    )
    # --- Full shot-by-shot mode (existing) ---
    shots: Optional[List[ShotModel]] = None
    reflection: Optional[str] = Field(
        None,
        description="Player's 3-5 sentence reflection on the round. What stood out, what was good/bad, tendencies noticed."
    )

    @model_validator(mode="after")
    def validate_manual_course_rules(self):
        """Validate mutual exclusivity and shot restrictions for manual courses."""
        if self.manual_course is not None:
            if self.course_id is not None:
                raise ValueError("manual_course and course_id are mutually exclusive")
            if self.shots is not None and len(self.shots) > 0:
                raise ValueError("shots cannot be provided with manual_course (no yardage data)")
        return self


class CoachQuery(BaseModel):
    user_id: str
    question: str


class CoachChatRequest(BaseModel):
    """Request model for conversational coach endpoint."""
    user_id: str
    conversation_id: Optional[int] = None
    message: str
    round_id: Optional[int] = None


class Message(BaseModel):
    """A single message in a conversation."""
    role: str = Field(..., description="'user' or 'assistant'")
    content: str
    created_at: Optional[str] = None


class DrillRecommendation(BaseModel):
    priority: int = Field(..., description="Priority order: 1 = highest (order of appearance)")
    focus_area: str = Field("", description="e.g. '6-iron push', 'lag putting'")
    drill_name: str = Field("", description="Name of the drill")
    steps: List[str] = Field(default_factory=list, description="Drill steps, in order")
    instructions: str = Field("", description="`steps` joined into one string, for older clients")
    expected_outcome: str = Field("", description="What success looks like")


class CoachChatResponse(BaseModel):
    """Response model for conversational coach endpoint."""
    conversation_id: int
    message: Message
    answer: str = Field(..., description="Full natural-language coaching response")
    confidence: int = Field(
        ...,
        ge=1,
        le=5,
        description="Confidence in the advice: 1=thin data, 5=rich data"
    )
    key_insights: List[str] = Field(
        default_factory=list,
        description="2-4 bullet-point insights extracted from the data"
    )
    drill_recommendations: List[DrillRecommendation] = Field(
        default_factory=list,
        description="Ordered list of drills to address identified issues"
    )


class ConversationSummary(BaseModel):
    """Summary of a conversation for the list view."""
    id: int
    title: Optional[str] = None
    round_id: Optional[int] = None
    message_count: int = 0
    last_message_at: Optional[str] = None
    preview: Optional[str] = None


class CoachResponse(BaseModel):
    answer: str = Field(..., description="Full natural-language coaching response")
    confidence: int = Field(
        ...,
        ge=1,
        le=5,
        description="Confidence in the advice: 1=speculative, 5=highly data-backed"
    )
    key_insights: List[str] = Field(
        default_factory=list,
        description="2-4 bullet-point insights extracted from the data"
    )
    drill_recommendations: List[DrillRecommendation] = Field(
        default_factory=list,
        description="Ordered list of drills to address identified issues"
    )
    context: Optional[List[Dict[str, Any]]] = None

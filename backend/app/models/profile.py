"""Profile settings payload (PUT /api/v1/profile)."""
from typing import Optional

from pydantic import BaseModel, Field


class ProfileSettingsUpdate(BaseModel):
    """Omitted fields keep their stored value; an explicit null clears one."""
    user_id: str
    home_course_id: Optional[str] = None
    home_course_name: Optional[str] = None
    home_tee_name: Optional[str] = None
    home_tee_rating: Optional[float] = Field(None, ge=40, le=90)
    home_tee_slope: Optional[int] = Field(None, ge=55, le=155)
    home_course_par: Optional[int] = Field(None, ge=27, le=80)

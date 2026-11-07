"""User-scoped storage for the (single) LinkedIn profile per user."""

import uuid

import anthropic
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.client import AIError, structured_extract
from app.models.linkedin import LinkedInProfile
from app.schemas.linkedin import LinkedInProfileData

LINKEDIN_PROMPT = "linkedin_v1"
MAX_PROFILE_CHARS = 60_000


async def get_profile(session: AsyncSession, user_id: uuid.UUID) -> LinkedInProfile | None:
    result = await session.execute(
        select(LinkedInProfile).where(LinkedInProfile.user_id == user_id)
    )
    return result.scalar_one_or_none()


def confirmed(profile: LinkedInProfile | None) -> LinkedInProfileData | None:
    if profile is None or profile.data is None:
        return None
    return LinkedInProfileData.model_validate(profile.data)


async def parse_profile_text(client: anthropic.AsyncAnthropic, text: str) -> LinkedInProfileData:
    if len(text) > MAX_PROFILE_CHARS:
        raise AIError("That's more text than a LinkedIn profile usually has. Try the PDF export.")
    return await structured_extract(
        client,
        prompt=LINKEDIN_PROMPT,
        tag="linkedin_text",
        text=text,
        schema=LinkedInProfileData,
        what="linkedin parse",
        refusal_message="The AI couldn't process that profile. Try pasting the text instead.",
        too_long_message="That profile is too long to process in one go.",
    )


async def _get_or_create(session: AsyncSession, user_id: uuid.UUID) -> LinkedInProfile:
    profile = await get_profile(session, user_id)
    if profile is None:
        profile = LinkedInProfile(user_id=user_id)
        session.add(profile)
    return profile


async def save_pending(
    session: AsyncSession, user_id: uuid.UUID, data: LinkedInProfileData, source: str, url: str
) -> LinkedInProfile:
    profile = await _get_or_create(session, user_id)
    profile.pending = data.model_dump(mode="json")
    profile.source = source
    if url:
        profile.url = url
    await session.commit()
    return profile


async def confirm_pending(session: AsyncSession, user_id: uuid.UUID) -> LinkedInProfile | None:
    profile = await get_profile(session, user_id)
    if profile is None or profile.pending is None:
        return None
    profile.data, profile.pending = profile.pending, None
    await session.commit()
    return profile


async def discard_pending(session: AsyncSession, user_id: uuid.UUID) -> bool:
    profile = await get_profile(session, user_id)
    if profile is None or profile.pending is None:
        return False
    profile.pending = None
    await session.commit()
    return True


async def set_url(session: AsyncSession, user_id: uuid.UUID, url: str) -> LinkedInProfile:
    profile = await _get_or_create(session, user_id)
    profile.url = url
    await session.commit()
    return profile


async def delete_profile(session: AsyncSession, user_id: uuid.UUID) -> bool:
    result = await session.execute(
        delete(LinkedInProfile).where(LinkedInProfile.user_id == user_id)
    )
    await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]

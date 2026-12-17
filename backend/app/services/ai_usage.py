import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from fastapi import HTTPException, status
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.models.ai_usage import AIUsage
from app.models.user import User

logger = logging.getLogger(__name__)


class AIUsageService:
    """Tracks AI operations in the database and enforces the daily quota per user."""

    def reserve(self, db: Session, user_id: str, operation: str, max_daily_operations: int) -> str:
        """
        Counts one operation against the user's quota before it runs and commits. Failed operations
        count too, because the provider may have charged for them. Returns the usage ID.
        """
        # Lock the user's row: parallel requests would otherwise all see the same count and pass.
        db.query(User.id).filter(User.id == user_id).with_for_update(key_share=True).first()
        used = (
            db.query(func.count(AIUsage.id))
            .filter(AIUsage.user_id == user_id, AIUsage.created_at > datetime.now(timezone.utc) - timedelta(days=1))
            .scalar()
        )
        if used >= max_daily_operations:
            db.rollback()
            logger.warning("User %s exceeded daily AI quota (%d operations)", user_id, max_daily_operations)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Daily AI usage quota reached ({max_daily_operations} requests/day). Please try again tomorrow.",
                headers={"Retry-After": "86400"}
            )
        usage = AIUsage(user_id=user_id, operation=operation)
        db.add(usage)
        db.flush()
        usage_id = usage.id
        db.commit()
        return usage_id

    def record_result(self, db: Session, usage_id: str, result: Dict[str, Any]) -> None:
        """Adds model and token numbers to a reserved operation once it has succeeded, and commits."""
        model, tokens = result.get("model"), result.get("token_count", 0)
        db.query(AIUsage).filter(AIUsage.id == usage_id).update({"model": model, "token_count": tokens})
        db.commit()
        logger.info(
            "AI operation completed: usage=%s model=%s tokens=%d latency=%.1fms",
            usage_id, model, tokens, result.get("latency_ms", 0.0),
            extra={"usage_id": usage_id, "model": model, "token_count": tokens, "latency_ms": result.get("latency_ms", 0.0)},
        )

    def get_system_metrics(self, db: Session) -> Dict[str, Any]:
        """Returns high-level system-wide AI usage metrics for observability."""
        requests, embeddings, tokens, users = db.query(
            func.count(AIUsage.id),
            func.count(case((AIUsage.operation == "document_embedding", 1))),
            func.coalesce(func.sum(AIUsage.token_count), 0),
            func.count(AIUsage.user_id.distinct()),
        ).one()
        return {
            "total_ai_requests": requests,
            "total_embeddings": embeddings,
            "total_estimated_tokens": tokens,
            "active_users_tracked": users,
        }


ai_usage_service = AIUsageService()

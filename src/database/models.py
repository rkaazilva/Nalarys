import datetime
from sqlalchemy import (
    Column, Integer, String, Float, Boolean, DateTime, ForeignKey, Text, JSON
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class Workspace(Base):
    __tablename__ = "workspaces"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(String(50), unique=True, index=True, nullable=False)
    name = Column(String(100), nullable=False)
    domain_type = Column(String(50), nullable=False, default="fashion_konveksi")  # e.g., fashion_konveksi, fnb_retail
    description = Column(Text, nullable=True)
    custom_positive_words = Column(JSON, default=list)
    custom_negative_words = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    posts = relationship("Post", back_populates="workspace", cascade="all, delete-orphan")
    comments = relationship("Comment", back_populates="workspace", cascade="all, delete-orphan")
    analyses = relationship("CommentAnalysis", back_populates="workspace", cascade="all, delete-orphan")
    recommendations = relationship("PrescriptiveRecommendation", back_populates="workspace", cascade="all, delete-orphan")
    forecasts = relationship("DemandForecast", back_populates="workspace", cascade="all, delete-orphan")
    profile_snapshots = relationship("ProfileSnapshot", back_populates="workspace", cascade="all, delete-orphan")
    monitored_objects = relationship("MonitoredObject", back_populates="workspace", cascade="all, delete-orphan")
    schedule = relationship("WorkspaceSchedule", back_populates="workspace", uselist=False, cascade="all, delete-orphan")
    scheduler_run_logs = relationship("SchedulerRunLog", back_populates="workspace", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Workspace {self.workspace_id} ({self.name} - {self.domain_type})>"


class MonitoredObject(Base):
    __tablename__ = "monitored_objects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    platform = Column(String(50), nullable=False, default="instagram")
    stream_type = Column(String(30), nullable=False, default="account")  # 'account', 'hashtag', 'keyword'
    username = Column(String(200), index=True, nullable=False)  # normalized target key (account, #tag, or keyword)
    content_value = Column(String(300), nullable=True)  # original OA Content cell (URL, #tag, or "keyword")
    brand_type = Column(String(20), nullable=False, default="own")  # 'own' or 'competitor'
    group_name = Column(String(100), nullable=True, default="Umum")
    include_keywords = Column(Text, nullable=True)  # semicolon-separated OA Include rules
    exclude_keywords = Column(Text, nullable=True)  # semicolon-separated OA Exclude rules
    note = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, index=True)
    last_synced_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    workspace = relationship("Workspace", back_populates="monitored_objects")

    def __repr__(self):
        return f"<MonitoredObject [{self.stream_type}] {self.username} ({self.brand_type}) [WS:{self.workspace_id}]>"


class ProfileSnapshot(Base):
    __tablename__ = "profile_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    platform = Column(String(50), nullable=False, default="instagram")
    username = Column(String(100), index=True, nullable=False)
    brand_type = Column(String(20), nullable=False, default="own")  # 'own' or 'competitor'
    full_name = Column(String(150), nullable=True)
    bio_text = Column(Text, nullable=True)
    followers_count = Column(Integer, nullable=True)
    following_count = Column(Integer, nullable=True)
    posts_count = Column(Integer, nullable=True)
    profile_url = Column(String(300), nullable=True)
    captured_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)

    # Relationships
    workspace = relationship("Workspace", back_populates="profile_snapshots")

    def __repr__(self):
        return f"<ProfileSnapshot @{self.username} followers={self.followers_count} [WS:{self.workspace_id}]>"


class Post(Base):
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    post_id = Column(String(100), index=True, nullable=False)
    platform = Column(String(50), nullable=False, default="instagram")  # 'instagram', 'tiktok', 'shopee'
    brand_name = Column(String(150), index=True, nullable=False)
    author_username = Column(String(150), nullable=True)  # original creator/publisher handle (especially for hashtag/keyword/ONM)
    brand_type = Column(String(20), nullable=False, default="own")  # 'own' or 'competitor'
    source_stream_type = Column(String(30), nullable=True, default="account")  # 'account', 'hashtag', 'keyword'
    post_type = Column(String(30), nullable=True, default="post")  # 'post', 'carousel', 'reel', 'video', 'article'
    post_url = Column(String(500), nullable=True)
    thumbnail_url = Column(String(600), nullable=True)
    audio_info = Column(String(250), nullable=True)
    duration_sec = Column(Integer, nullable=True)
    hashtags = Column(JSON, default=list)
    mentions = Column(JSON, default=list)
    product_category = Column(String(100), index=True, nullable=True)
    price_mentioned = Column(Float, nullable=True)
    sold_count = Column(Integer, nullable=True, default=None)
    rating_score = Column(Float, nullable=True, default=None)
    content_text = Column(Text, nullable=False)
    likes_count = Column(Integer, default=0)
    comments_count = Column(Integer, default=0)
    views_count = Column(Integer, default=0)
    shares_count = Column(Integer, default=0)
    saves_count = Column(Integer, default=0)
    posted_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    last_scraped_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)

    # Relationships
    workspace = relationship("Workspace", back_populates="posts")
    comments = relationship("Comment", back_populates="post", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Post {self.post_id} [WS:{self.workspace_id}] ({self.brand_name})>"


class Comment(Base):
    __tablename__ = "comments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    post_id = Column(Integer, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False, index=True)
    comment_id = Column(String(100), index=True, nullable=False)
    author = Column(String(100), default="anonymous")
    text_raw = Column(Text, nullable=False)
    text_clean = Column(Text, nullable=True)
    comment_url = Column(String(500), nullable=True)
    is_brand_reply = Column(Boolean, default=False)
    commented_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    workspace = relationship("Workspace", back_populates="comments")
    post = relationship("Post", back_populates="comments")
    analysis = relationship("CommentAnalysis", back_populates="comment", uselist=False, cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Comment {self.comment_id} [WS:{self.workspace_id}]>"


class CommentAnalysis(Base):
    __tablename__ = "comment_analyses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    comment_id = Column(Integer, ForeignKey("comments.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)

    # Buying Intent
    buying_intent = Column(Boolean, default=False, index=True)
    buying_intent_score = Column(Float, default=0.0)

    # Price Sensitivity
    price_sensitivity = Column(Boolean, default=False, index=True)
    price_sensitivity_type = Column(String(50), nullable=True)  # 'expensive', 'competitor_comparison', 'bargain'

    # Product Friction / Quality Gap
    friction_detected = Column(Boolean, default=False, index=True)
    friction_category = Column(String(50), nullable=True)  # 'material_thin', 'sizing_issue', 'stitching', 'shipping_delay'
    friction_score = Column(Float, default=0.0)

    # Extracted Attributes (size, color, fabric, etc.)
    extracted_attributes = Column(JSON, default=dict)
    sentiment = Column(String(20), default="neutral", index=True)
    predicted_sentiment = Column(String(20), nullable=True, default=None)
    topic = Column(String(60), nullable=True, index=True)
    is_manual_sentiment = Column(Boolean, default=False)

    analyzed_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    workspace = relationship("Workspace", back_populates="analyses")
    comment = relationship("Comment", back_populates="analysis")

    def __repr__(self):
        return f"<Analysis for Comment {self.comment_id} [WS:{self.workspace_id}]>"


class PrescriptiveRecommendation(Base):
    __tablename__ = "prescriptive_recommendations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    pillar = Column(String(50), nullable=False, index=True)  # 'PRICING_MARGIN', 'UNMET_DEMAND', 'DEADSTOCK_MITIGATION'
    title = Column(String(200), nullable=False)
    target_brand = Column(String(100), nullable=False)
    target_category = Column(String(100), nullable=True)

    # Prescriptive Action Card Anatomy
    what_happened = Column(Text, nullable=False)
    why_it_matters = Column(Text, nullable=False)
    action_recommendation = Column(Text, nullable=False)
    financial_impact_est = Column(String(150), nullable=False)

    urgency = Column(String(20), default="MEDIUM")  # 'HIGH', 'MEDIUM', 'LOW'
    status = Column(String(20), default="ACTIVE")   # 'ACTIVE', 'RESOLVED', 'DISMISSED'
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    workspace = relationship("Workspace", back_populates="recommendations")

    def __repr__(self):
        return f"<Recommendation [{self.pillar}] {self.title} [WS:{self.workspace_id}]>"


class DemandForecast(Base):
    __tablename__ = "demand_forecasts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    product_category = Column(String(100), index=True, nullable=False)
    forecast_date = Column(DateTime, index=True, nullable=False)
    predicted_demand_units = Column(Float, nullable=False)
    predicted_growth_pct = Column(Float, nullable=False)
    confidence_interval_low = Column(Float, nullable=True)
    confidence_interval_high = Column(Float, nullable=True)
    features_used = Column(JSON, default=dict)
    model_version = Column(String(50), default="xgboost_v1.0")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    # Relationships
    workspace = relationship("Workspace", back_populates="forecasts")

    def __repr__(self):
        return f"<DemandForecast {self.product_category} date={self.forecast_date} [WS:{self.workspace_id}]>"


class PublicAuditCache(Base):
    __tablename__ = "public_audit_cache"

    id = Column(Integer, primary_key=True, autoincrement=True)
    platform = Column(String(30), index=True, nullable=False)
    username = Column(String(150), index=True, nullable=False)
    payload_json = Column(JSON, nullable=False)
    scanned_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    hit_count = Column(Integer, default=1)

    def __repr__(self):
        return f"<PublicAuditCache [{self.platform}] @{self.username} hits={self.hit_count}>"


class PublicLead(Base):
    __tablename__ = "public_leads"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False)
    contact_wa = Column(String(60), nullable=False)
    brand_or_account = Column(String(150), nullable=True)
    platform = Column(String(30), default="instagram")
    scanned_username = Column(String(150), nullable=True)
    package_interest = Column(String(120), nullable=False)
    notes = Column(Text, nullable=True)
    status = Column(String(30), default="NEW")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)

    def __repr__(self):
        return f"<PublicLead {self.name} ({self.contact_wa}) -> {self.package_interest}>"


class WorkspaceSchedule(Base):
    __tablename__ = "workspace_schedules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    enabled = Column(Boolean, default=False, index=True)
    interval_hours = Column(Integer, default=24)
    cron_hour_wib = Column(Integer, default=7)
    days_lookback = Column(Integer, default=7)
    max_posts = Column(Integer, default=30)
    quick_comments = Column(Boolean, default=False)
    platforms_json = Column(JSON, default=lambda: ["instagram", "tiktok", "youtube", "onm"])
    last_run_at = Column(DateTime, nullable=True)
    next_run_at = Column(DateTime, nullable=True, index=True)
    last_status = Column(String(30), default="IDLE")
    last_summary = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    workspace = relationship("Workspace", back_populates="schedule")

    def __repr__(self):
        return f"<WorkspaceSchedule WS:{self.workspace_id} enabled={self.enabled} status={self.last_status}>"


class SchedulerRunLog(Base):
    __tablename__ = "scheduler_run_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    trigger_type = Column(String(20), default="scheduled")
    status = Column(String(30), default="RUNNING")
    started_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    finished_at = Column(DateTime, nullable=True)
    posts_added = Column(Integer, default=0)
    posts_updated = Column(Integer, default=0)
    comments_added = Column(Integer, default=0)
    snapshots_saved = Column(Integer, default=0)
    sla_unanswered_count = Column(Integer, nullable=True)
    sla_avg_reply_hours = Column(Float, nullable=True)
    message = Column(Text, nullable=True)

    workspace = relationship("Workspace", back_populates="scheduler_run_logs")

    def __repr__(self):
        return f"<SchedulerRunLog WS:{self.workspace_id} {self.trigger_type} {self.status}>"

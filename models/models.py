from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timezone, timedelta
from flask_login import UserMixin
from sqlalchemy import PrimaryKeyConstraint, ForeignKeyConstraint
from enum import Enum

db = SQLAlchemy()

class Status(Enum):
    PENDING = "Pending" 
    REVIEWED = "Reviewed" 
    ATTENDED = "Attended"
    NO_SHOW = "No Show"

class User(db.Model, UserMixin):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column(db.String(50), nullable=False)

class Laboratory(db.Model):
    __tablename__ = "laboratory"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    info = db.Column(db.String(200), nullable=False)
    pages = db.relationship('Page', backref='laboratory', lazy=True)
    lab_inquiries = db.relationship('Inquiry', backref='laboratory', lazy=True)
    
    branches = db.relationship('Branch', backref='laboratory', lazy=True)
    lab_services = db.relationship('LabService', backref='laboratory', lazy=True)
    subscription = db.relationship(
    "Subscription",
    back_populates="laboratory",
    uselist=False,
)
Lab = Laboratory

class Branch(db.Model):
    __tablename__ = "branches"
    id = db.Column(db.Integer, primary_key=True)
    laboratory_id = db.Column(db.Integer, db.ForeignKey('laboratory.id'), nullable=False)   
    address = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(50))
    working_hours = db.Column(db.String(200))
    whatsapp_number = db.Column(db.String(64), unique=True, nullable=True, index=True)
   


class LabService(db.Model):
    __tablename__ = 'lab_services'
    id = db.Column(db.Integer, primary_key=True) # Incremental ID
    laboratory_id = db.Column(
        db.Integer,
        db.ForeignKey('laboratory.id'),
        nullable=False
    ) # Foreign Key linking to Laboratory
    name = db.Column(db.String(100), nullable=False,unique=True) # Name of the service (used for agent prompt and search)
    price = db.Column(db.Float, nullable=False) # Price of the test (used for agent prompt)
    duration = db.Column(db.Integer) # AI generation field for agent prompt
    patient_instructions = db.Column(db.TEXT, nullable=True) # Instructions for the patient regarding the test (used for agent prompt)
    description = db.Column(db.TEXT, nullable=True) # Description of the test (used for agent prompt and RAG search)
    alias_name = db.Column(db.JSON, nullable=True) # List of alias names for the test (used for agent and search)
    keywords = db.Column(db.JSON, nullable=True) # List of keywords for the test (used for agent and search)
    sample_type = db.Column(db.String(100)) # Sample type required for the test (used for agent prompt)




class Platform(db.Model):
    __tablename__ = 'platforms'
    id   = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    pages = db.relationship('Page', backref='platform', lazy=True)

      
class Inquiry(db.Model):
    __tablename__ = 'inquiries'
    id = db.Column(db.Integer, primary_key=True) # Incremental ID
    laboratory_id = db.Column(
        db.Integer,
        db.ForeignKey('laboratory.id'),
        nullable=False
    ) # Foreign Key linking to Laboratory
    prescription_img = db.Column(db.String(255), nullable=True) # Path/URL of the prescription image sent by the patient
    status = db.Column(db.Enum(Status), default=Status.PENDING) # Status of the inquiry
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc)) # Timestamp when saved to DB
    comes_from = db.Column(db.String(100)) # Source platform (e.g., WhatsApp, Facebook)
    phone_number = db.Column(db.String(20)) # Phone number of the sender
    ocr_extracted_text = db.Column(db.Text) # Text extracted from the image using OCR
    confidence_score = db.Column(db.Float) # OCR confidence score
    services_mentioned = db.Column(db.String(500)) # Services mentioned (used if the admin selects the tests manually during review)
    deleted_at = db.Column(db.DateTime, nullable=True) # Timestamp to track deletion of images older than 8 days
    deletion_reason = db.Column(db.String(50), nullable=True)

class Page(db.Model):
    __tablename__ = 'pages'
    __table_args__ = (
        PrimaryKeyConstraint('platform_id', 'page_id'),
    )
    laboratory_id = db.Column(db.Integer, db.ForeignKey('laboratory.id'), nullable=False)
    platform_id = db.Column(db.Integer, db.ForeignKey('platforms.id'), nullable=False)
    page_id = db.Column(db.String(100), nullable=False)
    token = db.Column(db.Text, nullable=False)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id'), nullable=True)  # ← جديد
    branch = db.relationship('Branch', backref='pages') 
    clients = db.relationship('Client', backref='page', lazy=True)

class Client(db.Model):
    __tablename__ = 'clients'

    __table_args__ = (
        PrimaryKeyConstraint(
            'platform_id',
            'page_id',
            'sender_id'
        ),
        ForeignKeyConstraint(
            ['platform_id', 'page_id'],
            ['pages.platform_id', 'pages.page_id']
        ),
    )

    platform_id = db.Column(db.Integer, nullable=False)
    page_id = db.Column(db.String(100), nullable=False)
    sender_id = db.Column(db.String(100), nullable=False)
    name = db.Column(db.String(120), nullable=True)
    phone_number = db.Column(db.String(20), nullable=True)

    # AI Memory
    summary = db.Column(db.Text)
    last_bot_message = db.Column(db.Text)
    expiration_date = db.Column(db.DateTime)

    chat_history = db.Column(
        db.JSON,
        nullable=False,
        default=list
    )

    # Human Handover
    handover = db.Column(
        db.Boolean,
        default=False,
        server_default=db.text("false"),
        nullable=False
    )

    # Inbox Management
    last_message_at = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True
    )

    unread_count = db.Column(
        db.Integer,
        default=0,
        server_default=db.text("0"),
        nullable=False
    )

    # Relationships
    messages = db.relationship(
        'Message',
        backref='client',
        lazy=True
    )
    
class Message(db.Model):
    __tablename__ = 'messages'

    __table_args__ = (
        ForeignKeyConstraint(
            ['platform_id', 'page_id', 'sender_id'],
            ['clients.platform_id', 'clients.page_id', 'clients.sender_id']
        ),

        db.UniqueConstraint(
            'platform_id',
            'page_id',
            'message_id',
            name='uq_platform_page_message'
        ),

        db.Index(
            'ix_messages_conversation',
            'platform_id',
            'page_id',
            'sender_id',
            'created_at'
        ),
    )

    id = db.Column(db.Integer, primary_key=True)

    # Conversation Identity
    platform_id = db.Column(db.Integer, nullable=False)
    page_id = db.Column(db.String(100), nullable=False)
    sender_id = db.Column(db.String(100), nullable=False)

    # Message Identity
    message_id = db.Column(db.String(255), nullable=True)

    # Message Information
    sender_type = db.Column(db.String(20), nullable=False)
    direction = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=True)

    # Delivery Status
    delivery_status = db.Column(
        db.String(20),
        nullable=True
    )

    # Timestamp
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False
    )
    message_type = db.Column(
            db.String(20),
            default="text",
            nullable=False
     )
    
    attachments = db.Column(
            db.JSON,
            default=list,
            nullable=False
    )    
class Complaint(db.Model):
    __tablename__ = 'complaints'
    id = db.Column(db.Integer, primary_key=True)
    phone_number = db.Column(db.String(20), nullable=False)
    complaint_text = db.Column(db.Text, nullable=False)
    status = db.Column(db.Enum(Status), default=Status.PENDING)  
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    comes_from = db.Column(db.String(100))


class Homevisit(db.Model):
    __tablename__='homevisits'
    id = db.Column(db.Integer, primary_key=True)
    reference_id = db.Column(db.String(20), unique=True, nullable=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    age = db.Column(db.String(50), nullable=True)
    details = db.Column(db.Text)
    date = db.Column(db.String(100))
    phone_number = db.Column(db.String(50))
    status = db.Column(db.Enum(Status), default=Status.PENDING)
    booking_time = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    time = db.Column(db.String(20), nullable=True)
    comes_from = db.Column(db.String(100))
    address = db.Column(db.String(255), nullable=False)
    location_url = db.Column(db.Text, nullable=True)
    branch_id = db.Column(db.Integer, db.ForeignKey('branches.id'), nullable=True, index=True)
    branch = db.relationship('Branch', backref='homevisits')

class RequestCounter(db.Model):
    __tablename__ = 'request_counter'
    id = db.Column(db.Integer, primary_key=True)
    count = db.Column(db.Integer, default=1000)

    def decrement(self):
        db.session.query(RequestCounter).filter(
            RequestCounter.id == self.id,
            RequestCounter.count > 0
        ).update({RequestCounter.count: RequestCounter.count - 1})
        db.session.commit()    

class Subscription(db.Model):
    __tablename__ = "subscriptions"
    id = db.Column(db.Integer, primary_key=True)
    laboratory_id = db.Column(db.Integer, db.ForeignKey('laboratory.id'), nullable=False, unique=True)
    plan_name = db.Column(db.String(100),default="Standard", nullable=False)
    message_limit = db.Column(db.Integer,default=5000,nullable=False)
    message_used = db.Column(db.Integer,default=0,nullable=False)
    grace_limit = db.Column(db.Integer,default=50,nullable=False)
    estimated_cost = db.Column(db.Float,default=0.0,nullable=False)
    start_date = db.Column(db.DateTime)
    end_date = db.Column(db.DateTime)
    renew_count = db.Column(db.Integer,default=0,nullable=False)
    last_renewed_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    laboratory = db.relationship(
       "Laboratory",
       back_populates="subscription",
      )    
     

    is_active = db.Column(
    db.Boolean,
    default=True,
    nullable=False,
       )   

class Feedback(db.Model):
    __tablename__ = "feedbacks"
    id = db.Column(db.Integer, primary_key=True) # Incremental ID for the feedback entry
    reference_id = db.Column(db.String(50), nullable=False) # Reference ID linking feedback to a specific booking or interaction
    name = db.Column(db.String(50), nullable=False) # Name of the person leaving the feedback
    phone_number = db.Column(db.String(50), nullable=False) # Phone number of the person leaving the feedback
    overall_rating = db.Column(db.Integer, nullable=False) # Overall rating score (e.g., 1 to 5)
    ease_of_use = db.Column(db.Integer, nullable=False) # Rating specifically for ease of use
    feedback_text = db.Column(db.Text, nullable=True) # Optional text provided by the user for additional comments
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc)) # Timestamp when the feedback was submitted    

class TenantSettings(db.Model):
    __tablename__ = "tenant_settings"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.String(50), unique=True, nullable=False)
    
    # 1. الإيميل اللي العميل عايز يستلم عليه الرسائل
    notification_email = db.Column(db.String(255), nullable=True)
    
    # 2. نص الـ Token الخاص بـ Gmail اللي هيرجع من Google
    gmail_token_json = db.Column(db.Text, nullable=True)          
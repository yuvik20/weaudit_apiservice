#!/usr/bin/env python3
"""
Script to create a default admin user in the database
Run this once to create an initial user for login
"""

from dotenv import load_dotenv
import os
from apps.db.base import engine, Base
from apps.db.models import User
from sqlalchemy.orm import Session
from sqlalchemy import text, inspect

load_dotenv()

def create_default_user():
    """Create a default admin user if it doesn't exist"""
    
    # Ensure schema exists
    with Session(engine) as session:
        try:
            session.execute(text("CREATE SCHEMA IF NOT EXISTS winaudit"))
            session.commit()
            print("✅ Schema 'winaudit' verified")
        except Exception as e:
            print(f"Schema creation note: {e}")
    
    # Check if users table exists
    inspector = inspect(engine)
    tables_in_schema = inspector.get_table_names(schema='winaudit')
    
    if 'users' not in tables_in_schema:
        print("Creating users table...")
        # Create users table using SQL
        create_table_sql = text("""
        CREATE TABLE IF NOT EXISTS winaudit.users (
            id SERIAL PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            role VARCHAR(50) DEFAULT 'user',
            is_active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE INDEX IF NOT EXISTS idx_users_email ON winaudit.users(email);
        """)
        
        with Session(engine) as session:
            try:
                session.execute(create_table_sql)
                session.commit()
                print("✅ Users table created successfully")
            except Exception as e:
                print(f"❌ Error creating users table: {str(e)}")
                session.rollback()
                raise
    else:
        print("✅ Users table already exists")
    
    # Create default user
    with Session(engine) as session:
        try:
            # Check if admin user exists
            admin_user = session.query(User).filter_by(email='admin@wewin.com').first()
            
            if admin_user:
                print("✅ Default admin user already exists")
                print(f"   Email: {admin_user.email}")
                print(f"   Name: {admin_user.name}")
                print(f"   Role: {admin_user.role}")
            else:
                # Create new admin user
                admin_user = User(
                    name='Admin',
                    email='admin@wewin.com',
                    role='admin',
                    is_active=True
                )
                admin_user.set_password('admin123')  # Default password
                session.add(admin_user)
                session.commit()
                print("✅ Default admin user created successfully!")
                print("   Email: admin@wewin.com")
                print("   Password: admin123")
                print("   ⚠️  Please change the password after first login!")
            
            # Also create a test user for convenience
            test_user = session.query(User).filter_by(email='test@example.com').first()
            if not test_user:
                test_user = User(
                    name='Test User',
                    email='test@example.com',
                    role='user',
                    is_active=True
                )
                test_user.set_password('test123')
                session.add(test_user)
                session.commit()
                print("✅ Test user created!")
                print("   Email: test@example.com")
                print("   Password: test123")
            
        except Exception as e:
            print(f"❌ Error creating user: {str(e)}")
            session.rollback()
            raise

if __name__ == "__main__":
    print("Creating default users...")
    try:
        create_default_user()
        print("\n✅ Setup complete! You can now login with:")
        print("   - admin@wewin.com / admin123")
        print("   - test@example.com / test123")
    except Exception as e:
        print(f"\n❌ Setup failed: {str(e)}")
        print("Please check your database connection in .env file")


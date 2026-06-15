from database import SessionLocal, engine
import models
import auth


models.Base.metadata.create_all(bind=engine)

db = SessionLocal()
try:
    admin = db.query(models.User).filter(models.User.username == "admin").first()
    if not admin:
        admin = models.User(
            username="admin",
            hashed_pw=auth.hash_password("admin123"),
            role="admin",
        )
        db.add(admin)
        db.commit()
        print("Admin user created. Username: admin | Password: admin123")
    else:
        changed = False
        if admin.role != "admin":
            admin.role = "admin"
            changed = True
        if not auth.verify_password("admin123", admin.hashed_pw):
            admin.hashed_pw = auth.hash_password("admin123")
            changed = True
            print("Admin password reset to default: admin123")
        if changed:
            db.commit()
            print("Admin user updated.")
        else:
            print("Admin user already exists. Username: admin | Password: admin123")
except Exception as e:
    db.rollback()
    print(f"Error: {e}")
finally:
    db.close()

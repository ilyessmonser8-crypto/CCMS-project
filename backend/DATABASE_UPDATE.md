# Database Schema Update

## ⚠️ Important: Database Migration Required

The client model has been significantly expanded with many new fields. If you have an existing database, you need to update it.

### Option 1: Fresh Start (Recommended for Development)
Delete the existing database file and let SQLAlchemy recreate it:

```bash
# Windows PowerShell
Remove-Item backend\bank.db

# Linux/Mac
rm backend/bank.db
```

Then restart your backend server - it will automatically create the new schema.

### Option 2: Manual Migration (For Production)
If you have important data, you'll need to:
1. Export existing data
2. Delete the database
3. Restart to create new schema
4. Re-import data with new fields

## New Client Fields Added

### Basic Information
- `date_of_birth` - Date of birth
- `national_id` - National ID or Passport (unique)
- `phone_number` - Contact phone
- `email` - Email address

### Address Information
- `address` - Street address
- `city` - City name
- `postal_code` - Postal/ZIP code
- `country` - Country (defaults to Morocco)

### Banking Information
- `account_number` - Bank account number (unique, auto-generated if not provided)
- `account_balance` - Current account balance
- `credit_score` - Credit score (0-850)
- `employment_status` - Employment status
- `employer_name` - Employer name
- `occupation` - Job title/occupation

### Status & Metadata
- `status` - Client status (Active/Inactive/Suspended)
- `registration_date` - Auto-set on creation
- `last_updated` - Auto-updated on changes
- `notes` - Internal notes

## API Changes

- `POST /clients/` - Now accepts all new fields (most are optional)
- `GET /clients/` - Returns all client fields
- `GET /clients/{client_id}` - New endpoint for individual client details
- PDF reports now include all new information

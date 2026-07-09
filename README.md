# Property Management System (Flask)

Flask website for flat search with admin panel and XLSX import.

## Features
- User-side search by BHK, furnishing type, rent range, and locality
- Only `Available` properties are shown in search results
- Property detail page + contact enquiry form
- Admin login, dashboard stats, add/edit/delete property
- Admin can mark flats as `Rented`, and those disappear from search results
- Auto-import properties from first `.xlsx` file found in project root or `data/`

## Setup
1. Place your Excel file in project root or `data/`.
2. Install dependencies:
   - `pip install -r requirements.txt`
3. Run:
   - `python app.py`
4. Open:
   - [http://127.0.0.1:5000](http://127.0.0.1:5000)

## Admin Login
- Username: `admin`
- Password: `admin123`

## Expected Excel columns (flexible names supported)
- `title`, `bhk`, `furnishing` / `furnishing_type`, `rent`, `locality`
- Optional: `description`, `image_url`, `status`, `parking`, `pet_friendly`, `floor_number`

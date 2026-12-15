# ScAdmin3 — School Management System

ScAdmin3 is a web-based school administration app built with **Django** and **MySQL**. It gives admins, teachers and students their own dashboards for managing classes, attendance, grades, fees, timetables and report cards, all in one place.

---

## ✨ Features

### 👩‍💼 Admin
- Dashboard with a school-wide overview
- Add, edit and delete **students, teachers, classes, subjects, enrollments, fee structures, payments, timetable entries and academic sessions**
- Reports page with key school statistics
- Manage the current **academic session and term** (only one session can be current at a time)
- Full access to the Django admin at `/admin/`

### 👨‍🏫 Teacher
- Dashboard showing assigned subjects and classes
- **Mark attendance** per subject (Present / Absent / Late)
- **Enter grades** per term, with letter grades assigned automatically
- View "My Students" and the weekly timetable
- Timetable checks stop a teacher being double-booked

### 🎓 Student
- Personal dashboard
- View **grades**, **attendance history** and **fee status**
- Download/print a **report card**
- View and print **payment receipts** (auto-numbered, e.g. `RCP-20261204-A1B2C3`)

### 🔐 Accounts & security
- Role-based access (Admin, Teacher, Accountant, Parent, Student) with a custom user model
- Each role is sent to its own dashboard after login
- Password change and profile pages
- Custom 403 and 404 pages
- Secrets and database settings kept in a `.env` file (never committed)

---

## 📊 Grading scale

| Score  | Grade |
|--------|-------|
| 90–100 | A+    |
| 80–89  | A     |
| 70–79  | B     |
| 60–69  | C     |
| 50–59  | D     |
| 0–49   | F     |

---

## 🛠️ Tech stack

| Layer      | Technology                         |
|------------|------------------------------------|
| Backend    | Python, Django 5.2                 |
| Database   | MySQL (via PyMySQL)                |
| Frontend   | Django templates, HTML, CSS        |
| Config     | python-decouple (`.env` file)      |
| Images     | Pillow (profile pictures)          |

---

## 📁 Project structure

```
ScAdmin3/
├── ScAdmin3/              # Project settings, URLs, templates
│   ├── settings.py
│   ├── urls.py
│   └── templates/         # Dashboards, forms, report card, receipt, etc.
├── core/                  # Main app
│   ├── models.py          # User, Teacher, Student, Class, Subject, Grade, Fees...
│   ├── views.py
│   ├── forms.py
│   ├── urls.py
│   ├── tests.py
│   └── management/commands/seed.py   # Demo data
├── static/                # CSS and images
├── .env.example           # Template for your environment variables
├── requirements.txt
└── manage.py
```

---

## 🚀 Getting started

### Prerequisites
- Python 3.10+
- MySQL server
- Git

### 1. Clone the repository
```bash
git clone https://github.com/Cash-Eze2/ScAdmin3.git
cd ScAdmin3
```

### 2. Create and activate a virtual environment
```bash
python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Create the MySQL database
```sql
CREATE DATABASE scadmin CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'scadmin_user'@'localhost' IDENTIFIED BY 'your-mysql-password';
GRANT ALL PRIVILEGES ON scadmin.* TO 'scadmin_user'@'localhost';
FLUSH PRIVILEGES;
```

### 5. Set up your environment variables
Copy the example file and fill in your own values:
```bash
cp .env.example .env
```

```env
SECRET_KEY=paste-a-new-secret-key-here
DEBUG=True
ALLOWED_HOSTS=127.0.0.1,localhost
DB_NAME=scadmin
DB_USER=scadmin_user
DB_PASSWORD=your-mysql-password
DB_HOST=127.0.0.1
DB_PORT=3306
```

Generate a fresh secret key with:
```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

> ⚠️ Never commit your `.env` file.

### 6. Run migrations
```bash
python manage.py migrate
```

### 7. Create an admin account
```bash
python manage.py createsuperuser
```
Superusers are automatically given the **Admin** role.

### 8. (Optional) Load demo data
```bash
python manage.py seed
```
This creates JHS classes (`JHS 1A`, `JHS 2A`) and lower-school classes (`Creche`, `KG 2B`, `Basic 4A`), plus subjects, timetables, attendance, grades and fees.

The demo accounts include:

| Role       | Username   |
|------------|------------|
| Admin      | `demo_admin` |
| Accountant | `bursar`   |
| Teacher    | `teacher1` |
| Parent     | `parent1`  |
| Student    | `student1` |

The demo password is printed in the terminal when the seed finishes. Use demo data for local testing only.

### 9. Start the server
```bash
python manage.py runserver
```
Open **http://127.0.0.1:8000/** and log in.

---

## 🧭 Main pages

| URL                     | Who       | Purpose                          |
|-------------------------|-----------|----------------------------------|
| `/`                     | Everyone  | Login                            |
| `/admin-dashboard/`     | Admin     | Admin overview                   |
| `/manage/<kind>/`       | Admin     | Manage records                   |
| `/reports/`             | Admin     | School reports                   |
| `/teacher-dashboard/`   | Teacher   | Teacher overview                 |
| `/subjects/`            | Teacher   | Subjects, attendance and grades  |
| `/timetable/`           | All       | Weekly timetable                 |
| `/student-dashboard/`   | Student   | Student overview                 |
| `/my-grades/`           | Student   | Grades                           |
| `/my-attendance/`       | Student   | Attendance                       |
| `/my-fees/`             | Student   | Fees and receipts                |
| `/report-card/`         | Student   | Report card                      |
| `/profile/`             | All       | Profile and password change      |
| `/admin/`               | Admin     | Django admin                     |

---

## 🧪 Running tests
```bash
python manage.py test core
```

---

## 🗺️ Roadmap
- [ ] Parent/guardian portal
- [ ] Online fee payments
- [ ] Email/SMS notifications
- [ ] Export reports to PDF/Excel

---

## 🤝 Contributing
1. Fork the repo
2. Create a branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m "Add my feature"`
4. Push: `git push origin feature/my-feature`
5. Open a pull request

---

## 👤 Author
**Cash-Eze2** — [GitHub](https://github.com/Cash-Eze2)

---

## 📄 License
This project is for educational use. Add a license (e.g. MIT) if you plan to share it publicly.

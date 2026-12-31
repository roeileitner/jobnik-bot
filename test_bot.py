"""python test_bot.py - checks the filter. Add a line here whenever a job is wrongly sent or wrongly missed."""
import bot

HERE = "Tel Aviv, Israel"
CASES = [  # (expected grade, title, place): 2 = starred, 1 = sent, 0 = not sent
    (2, "Software Engineer Student", HERE), (2, "Part-Time Software Engineering BS/MS Intern, 2027", HERE),
    (2, "Embedded Software Student , Annapurna Labs", "IL, Haifa, Israel"), (2, "AI engineer intern", "Petah-Tikva"),
    (2, "סטודנט/ית לפיתוח תוכנה", "ירושלים"), (2, "BackEnd Engineer intern - Trust & Safety", "Petah Tikva"),
    (2, "Student - Cyber Research", "Be'er Sheva"), (2, "Chip Validation Software Student", "Yokneam, Israel"),
    (2, "DevOps Student (part time)", "Ra'anana"), (2, "Undergraduate Machine Learning Intern", "Raanana"),
    (1, "Student Researcher, 2027", HERE), (1, "SW QA student", "Haifa"), (1, "Data Analyst (Student Position)", "Herzliya"),
    (1, "NOC Service Analyst (Student Position)", "Jerusalem"), (1, "SOC analyst, student", "Hod Hasharon"),
    (1, "Formal Verification student", "Herzliya"), (1, "סטודנט.ית לצוות סימולטורים", "חולון"),
    (0, "Software Engineer", HERE), (0, "Internal Tools Engineer", HERE), (0, "International Sales Manager", HERE),
    (0, "Software Engineering Intern", "Chicago, IL"), (0, "Software Engineer Intern", "New York"),
    (0, "Software Student", "Matamoros, Mexico"), (0, "Research Scientist PhD Intern, 2027", HERE),
    (0, "Ms C Ph D Process Engineering Intern Camera Modules", "Israel"), (2, "Software Intern, BSc/MSc", HERE),
    (0, "Mechanical Engineering Student", "Holon"), (0, "HR Student", HERE), (0, "Marketing Intern", HERE),
    (0, "Student Success Manager", HERE), (0, "מתמחה במשפטים", "תל אביב"), (0, "סטודנט/ית להנדסת מכונות", "חיפה"),
    # seen on live boards, December 2026
    (2, "Software Developer Student", "Israel"), (1, "Customer Onboarding Operator - Student Position", "Haifa"),
    (2, "Analog Design Student, Software Tools", "Caesarea, Israel"), (1, "Physical Design Intern", "Yokneam"), (1, "CAD Support - Student", "TLV"),
    (1, "Networking Presales Support – Part time Internship", "Ra'anana, Center District, Israel"),
    (0, "Practical Engineering Student for Intel Kiryat Gat", "Israel, Kiryat-Gat"), (0, "סטודנט.ית לרווחה", "Netanya"),
    (0, "People and Training Programs Support Student - Kiryat Gat", "Israel, Kiryat-Gat"), (0, "Student Planner", "Haifa"),
    (0, "Aerodynamics student", "Haifa"), (0, "Process Engineer Student", "Migdal HaEmek"), (0, "NDI engineering Student", "Haifa"), (0, "מתמחים עתידיים", "Tel Aviv-Yafo"),
    (0, "סטודנט/ית ליחידת הביטחון", "Modi'in"), (0, "Hardware Engineering Student", "Haifa"), (0, "Business Development Student", HERE), (0, "Finance Student", HERE),
    (0, "דרושים מאבטחים לבר אילן - מתאים לסטודנטים", "רמת גן"), (0, "נציגי מוקד טלפוני חיפה - סטודנטים", "חיפה"),
    (0, "סטודנט/ית לשירות לקוחות", "תל אביב"), (0, "Call Center Student", HERE), (2, "סטודנט/ית לאבטחת מידע", "תל אביב"),
    (0, "Wix Store – Employee Experience Student", "תל אביב"), (0, "שגריר/ת סטודנטים טכנולוגי/ת Student Ambassador", "יפו"),
]


def main():
    wrong = [(want, bot.grade({"title": t, "where": w}), t, w) for want, t, w in CASES if bot.grade({"title": t, "where": w}) != want]
    for want, got, title, place in wrong:
        print(f"expected {want}, got {got}: {title} | {place}")
    print(f"{len(CASES) - len(wrong)} of {len(CASES)} correct")
    raise SystemExit(bool(wrong))


if __name__ == "__main__":
    main()

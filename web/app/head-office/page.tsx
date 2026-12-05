import HeadOfficeApp from "@/components/HeadOfficeApp";

// The head office app shows its own sign-in when signed out, so skip Next's instant-navigation check.
export const instant = false;

export const metadata = { title: "Head office · Hesa Stock" };

export default function HeadOfficePage() {
  return <HeadOfficeApp />;
}

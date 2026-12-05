import ManagerApp from "@/components/ManagerApp";

// The manager app shows its own sign-in when signed out, so skip Next's instant-navigation check.
export const instant = false;

export const metadata = { title: "Approvals · Hesa Stock" };

export default function ManagerPage() {
  return <ManagerApp />;
}

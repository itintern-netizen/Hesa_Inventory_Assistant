import Orders from "@/components/Orders";

// Shell shows sign-in instead of this page when signed out, so skip Next's instant-navigation check.
export const instant = false;

export const metadata = { title: "My Orders · Hesa Stock" };

export default function OrdersPage() {
  return <Orders />;
}

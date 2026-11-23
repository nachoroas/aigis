import { redirect } from "next/navigation";

// La raíz lleva a la demo (detrás del login)
export default function Home() {
  redirect("/demo");
}
